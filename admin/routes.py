import json
import os
import re
import secrets
import uuid
from collections import defaultdict
from flask import render_template, redirect, url_for, request, flash, jsonify, g, current_app, abort, session
from flask_login import login_user, logout_user, login_required, current_user
from datetime import datetime, timedelta
from werkzeug.utils import secure_filename
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from . import admin_bp
from . import ajuda
from . import relatorios_ia
from .tenant import tq, get_setting, save_setting, BASE_DOMAIN
from .auth import require_role
from .permissions import (agenda_scope, comissoes_scope, financeiro_scope,
                           financeiro_pode_acessar, current_profissional, is_administrador,
                           bloqueios_pode_gerenciar, tem_acesso_dashboard)
from models import (db, User, Lead, Setting, PageView, ROLES,
                    Cliente, AnamneseCapilar, AnamneseCorporal,
                    Categoria, Unidade, Profissional, Servico,
                    Agendamento, AgendamentoHistorico, BloqueioAgenda, ComissaoProfissional,
                    Expediente, ExpedienteDia, Comanda, ComandaItem, PagamentoComanda, CashbackCliente,
                    Pacote, PacoteItem, VendaPacote, VendaPacoteItem,
                    EscalaProfissionalUnidade, RecebimentoCliente,
                    ContaPagar, ContaReceber, FormaPagamento,
                    CategoriaProduto, CategoriaFinanceira, Produto, IntegracaoMeta, ContatoIgnorado,
                    IntegracaoMetaAds, AnuncioMeta, InsightDiarioAnuncio,
                    LEAD_STATUSES, LEAD_SOURCES, PERFIL_ACESSO, FORMA_PAGAMENTO, DIAS_SEMANA,
                    DIAS_SEMANA_ABREV, AGENDAMENTO_STATUS,
                    META_CANAIS, AtendimentoIAConversa, AtendimentoIAEvento, RenataRosaFunilLead,
                    RenataRosaFunilFoto, RenataRosaFunilStatusHistorico, STATUS_COMERCIAL_RR)
from themes import THEMES
from ai_attendance.gating import ia_disponivel
from ai_attendance.menu import get_or_create_menu_config, atualizar_opcoes
from ai_attendance.informacoes import get_or_create_info, atualizar_info
from renata_rosa_bot.gating import funil_ativo as rr_funil_ativo
from renata_rosa_bot.status_comercial import definir_status as rr_definir_status_comercial
from renata_rosa_bot.indicadores import calcular_indicadores as rr_calcular_indicadores
from renata_rosa_bot.menu import (get_or_create_menu_config as rr_get_or_create_menu_config,
                                   atualizar_opcoes as rr_atualizar_opcoes)
import meta_client
from crypto_utils import encrypt_token, decrypt_token


# ── Auth ─────────────────────────────────────────────────────────────────────

def _redirect_pos_login():
    """Pra onde mandar um usuário já autenticado que bateu numa URL de
    entrada (/, /login, /esqueci-senha, /resetar-senha) — nunca direto pro
    Dashboard sem checar, porque Dashboard é restrito a administrador/
    recepção (ver tem_acesso_dashboard()); perfis fora disso (profissional,
    atendente, pessoal, leitura) cairiam num 403 só de abrir o app (bug real:
    o atalho do PWA no iPhone aponta pra "/admin/", que redirecionava direto
    pro Dashboard sem essa checagem)."""
    if current_user.role == 'saas_admin':
        return redirect(url_for('saas_admin.dashboard'))
    if tem_acesso_dashboard():
        return redirect(url_for('admin.dashboard'))
    return redirect(url_for('admin.agenda'))


@admin_bp.route('/')
def index():
    if current_user.is_authenticated:
        return _redirect_pos_login()
    return redirect(url_for('admin.dashboard'))


def _buscar_user_por_login(identificador):
    """Login é exclusivamente por e-mail — o único identificador com
    constraint de unicidade E obrigatoriedade de verdade no banco
    (User.email, unique+not null). Username/CPF/telefone não autenticam mais
    (decisão de produto: e-mail único jeito de entrar)."""
    identificador = (identificador or '').strip().lower()
    if not identificador:
        return None
    return User.query.filter(db.func.lower(User.email) == identificador).first()


@admin_bp.route('/login', methods=['GET', 'POST'])
def login():
    # Só redireciona quem já está logado no GET (acessar a página sem enviar
    # nada). Um POST sempre processa as credenciais enviadas — mesmo com uma
    # sessão antiga ainda ativa no navegador — em vez de ignorá-las
    # silenciosamente e mandar de volta pra sessão anterior.
    if request.method == 'GET' and current_user.is_authenticated:
        return _redirect_pos_login()

    if not User.query.first():
        return redirect(url_for('admin.setup'))

    if request.method == 'POST':
        identificador = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        lembrar = bool(request.form.get('remember'))
        user = _buscar_user_por_login(identificador)
        if user and user.is_active and user.check_password(password):
            if current_user.is_authenticated and current_user.id != user.id:
                logout_user()
            login_user(user, remember=lembrar)
            return _redirect_pos_login()
        flash('E-mail ou senha incorretos.', 'error')

    return render_template('admin/login.html')


@admin_bp.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('admin.login'))


@admin_bp.route('/esqueci-senha', methods=['GET', 'POST'])
def forgot_password():
    if current_user.is_authenticated:
        return _redirect_pos_login()

    if request.method == 'POST':
        import secrets
        from datetime import timedelta
        from models import PasswordResetToken
        from .mail import send_email

        email = request.form.get('email', '').strip().lower()
        user = User.query.filter(db.func.lower(User.email) == email).first()
        if user:
            token = secrets.token_urlsafe(32)
            db.session.add(PasswordResetToken(
                user_id=user.id, token=token,
                expires_at=datetime.utcnow() + timedelta(hours=1),
            ))
            db.session.commit()
            link = url_for('admin.reset_password', token=token, _external=True)
            try:
                send_email(
                    user.email,
                    'Redefinição de senha — Unitto',
                    f'Olá, {user.name}.\n\n'
                    f'Recebemos uma solicitação para redefinir sua senha no Unitto.\n'
                    f'Clique no link abaixo para criar uma nova senha (válido por 1 hora):\n\n'
                    f'{link}\n\n'
                    f'Se você não solicitou isso, ignore este e-mail.',
                )
            except Exception:
                current_app.logger.exception('Falha ao enviar e-mail de reset de senha')

        flash('Se o e-mail informado estiver cadastrado, enviamos um link de redefinição de senha.', 'success')
        return redirect(url_for('admin.login'))

    return render_template('admin/forgot_password.html')


@admin_bp.route('/resetar-senha/<token>', methods=['GET', 'POST'])
def reset_password(token):
    if current_user.is_authenticated:
        return _redirect_pos_login()

    from models import PasswordResetToken
    reset = PasswordResetToken.query.filter_by(token=token).first()
    if not reset or not reset.is_valid():
        flash('Link de redefinição inválido ou expirado. Solicite um novo.', 'error')
        return redirect(url_for('admin.forgot_password'))

    if request.method == 'POST':
        password = request.form.get('password', '')
        password_confirm = request.form.get('password_confirm', '')
        if len(password) < 6:
            flash('A senha deve ter pelo menos 6 caracteres.', 'error')
        elif password != password_confirm:
            flash('As senhas não coincidem.', 'error')
        else:
            reset.user.set_password(password)
            reset.used = True
            db.session.commit()
            flash('Senha redefinida com sucesso. Faça login com a nova senha.', 'success')
            return redirect(url_for('admin.login'))

    return render_template('admin/reset_password.html', token=token)


@admin_bp.route('/setup', methods=['GET', 'POST'])
def setup():
    if User.query.first():
        return redirect(url_for('admin.login'))

    if request.method == 'POST':
        name     = request.form.get('name', '').strip()
        username = request.form.get('username', '').strip()
        email    = request.form.get('email', '').strip()
        phone    = request.form.get('phone', '').strip()
        password = request.form.get('password', '')
        confirm  = request.form.get('confirm', '')

        if not all([name, username, email, password]):
            flash('Preencha todos os campos obrigatórios.', 'error')
        elif password != confirm:
            flash('As senhas não coincidem.', 'error')
        elif len(password) < 6:
            flash('A senha deve ter pelo menos 6 caracteres.', 'error')
        else:
            user = User(name=name, username=username, email=email, phone=phone)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            login_user(user)
            flash('Conta criada com sucesso!', 'success')
            return redirect(url_for('admin.dashboard'))

    return render_template('admin/setup.html')


# ── Dashboard ─────────────────────────────────────────────────────────────────

@admin_bp.route('/dashboard')
@login_required
def dashboard():
    from datetime import date
    total  = tq(Lead).count()
    by_status = {s: tq(Lead).filter_by(status=s).count() for s, _ in LEAD_STATUSES}
    recent = tq(Lead).order_by(Lead.created_at.desc()).limit(8).all()

    theme_key  = get_setting('active_theme', 'default')
    theme_name = THEMES.get(theme_key, THEMES['default'])['name']

    mostrar_funil_rr = rr_funil_ativo(g.empresa)
    indicadores_rr = rr_calcular_indicadores(g.empresa) if mostrar_funil_rr else None

    return render_template('admin/dashboard.html',
        total=total,
        by_status=by_status,
        recent=recent,
        statuses=LEAD_STATUSES,
        theme_name=theme_name,
        theme_key=theme_key,
        hoje_iso=date.today().isoformat(),
        mostrar_funil_rr=mostrar_funil_rr,
        indicadores_rr=indicadores_rr,
    )


def _faturamento_por_dia(data_ini, data_fim):
    """Soma PagamentoComanda (de comandas fechadas) + RecebimentoCliente por
    dia, no intervalo [data_ini, data_fim]. Mesma fonte/critério usado no
    dashboard Financeiro (admin.financeiro): atribui o faturamento à data da
    comanda (Comanda.data), não à data em que o pagamento foi digitado."""
    from sqlalchemy import func
    _fechada = Comanda.status == 'fechada'
    _eid = g.get('empresa_id')
    _ec = (Comanda.empresa_id == _eid,) if _eid else ()
    _er = (RecebimentoCliente.empresa_id == _eid,) if _eid else ()

    fat_dias = {}
    rows = db.session.query(
        Comanda.data, func.sum(PagamentoComanda.valor)
    ).join(PagamentoComanda).filter(
        _fechada, Comanda.data >= data_ini, Comanda.data <= data_fim, *_ec
    ).group_by(Comanda.data).all()
    for d, v in rows:
        fat_dias[d] = float(v or 0)
    rows_rec = db.session.query(
        RecebimentoCliente.data, func.sum(RecebimentoCliente.valor)
    ).filter(
        RecebimentoCliente.data >= data_ini, RecebimentoCliente.data <= data_fim, *_er
    ).group_by(RecebimentoCliente.data).all()
    for d, v in rows_rec:
        fat_dias[d] = fat_dias.get(d, 0) + float(v or 0)
    return fat_dias


@admin_bp.route('/dashboard/faturamento')
@login_required
def dashboard_faturamento():
    """Dados do gráfico de faturamento do Dashboard — mesma visão (empresa
    toda) do dashboard Financeiro. Restrito a administrador via
    _ADMIN_ONLY_ENDPOINTS (admin/__init__.py), igual à rota 'financeiro'."""
    from datetime import date, timedelta

    hoje = date.today()
    periodo = request.args.get('periodo', 'dia')

    if periodo == 'semana':
        data_ini = hoje - timedelta(days=hoje.weekday())
        data_fim = hoje
    elif periodo == 'mes':
        data_ini = hoje.replace(day=1)
        data_fim = hoje
    elif periodo == 'personalizado':
        try:
            data_ini = date.fromisoformat(request.args.get('data_ini', ''))
            data_fim = date.fromisoformat(request.args.get('data_fim', ''))
        except ValueError:
            return jsonify({'error': 'Datas inválidas.'}), 400
        if data_fim < data_ini:
            data_ini, data_fim = data_fim, data_ini
        if (data_fim - data_ini).days > 366:
            return jsonify({'error': 'Selecione um período de até 366 dias.'}), 400
    else:
        periodo = 'dia'
        data_ini = data_fim = hoje

    fat_dias = _faturamento_por_dia(data_ini, data_fim)
    dias   = [data_ini + timedelta(days=i) for i in range((data_fim - data_ini).days + 1)]
    labels = [d.strftime('%d/%m') for d in dias]
    values = [fat_dias.get(d, 0) for d in dias]

    return jsonify({
        'periodo': periodo,
        'labels': labels,
        'values': values,
        'total': sum(values),
        'data_ini': data_ini.isoformat(),
        'data_fim': data_fim.isoformat(),
    })


# ── Leads ─────────────────────────────────────────────────────────────────────

@admin_bp.route('/leads')
@login_required
def leads():
    status_filter      = request.args.get('status', '')
    source_filter      = request.args.get('source', '')
    q                  = request.args.get('q', '').strip()
    mostrar_funil_rr   = rr_funil_ativo(g.empresa)
    temperatura_filter = request.args.get('temperatura', '') if mostrar_funil_rr else ''

    query = tq(Lead)
    if status_filter:
        query = query.filter_by(status=status_filter)
    if source_filter:
        query = query.filter_by(source=source_filter)
    if q:
        like = f'%{q}%'
        query = query.filter(
            db.or_(Lead.name.ilike(like), Lead.phone.ilike(like), Lead.email.ilike(like))
        )
    if temperatura_filter:
        query = query.join(RenataRosaFunilLead).filter(RenataRosaFunilLead.classificacao == temperatura_filter)

    all_leads = query.order_by(Lead.created_at.desc()).all()

    return render_template('admin/leads.html',
        leads=all_leads,
        statuses=LEAD_STATUSES,
        sources=LEAD_SOURCES,
        status_filter=status_filter,
        source_filter=source_filter,
        q=q,
        mostrar_funil_rr=mostrar_funil_rr,
        temperatura_filter=temperatura_filter,
        texto_whatsapp_lead=_texto_whatsapp_lead,
    )


@admin_bp.route('/leads/new', methods=['GET', 'POST'])
@login_required
def lead_new():
    if request.method == 'POST':
        lead = Lead(
            name    = request.form.get('name', '').strip() or None,
            phone   = request.form.get('phone', '').strip(),
            email   = request.form.get('email', '').strip() or None,
            source  = request.form.get('source', 'manual'),
            service = request.form.get('service', '').strip() or None,
            message = request.form.get('message', '').strip() or None,
            status  = request.form.get('status', 'novo'),
            unit    = request.form.get('unit', '').strip() or None,
        )
        if not lead.phone:
            flash('Telefone é obrigatório.', 'error')
        else:
            db.session.add(lead)
            db.session.commit()
            flash('Lead criado com sucesso.', 'success')
            return redirect(url_for('admin.lead_detail', lead_id=lead.id))

    return render_template('admin/lead_form.html',
        lead=None, statuses=LEAD_STATUSES, sources=LEAD_SOURCES)


def _texto_whatsapp_lead(lead, empresa):
    """Mensagem pré-preenchida no botão de WhatsApp da tela de Lead — nunca
    enviada sozinha (só preenche o campo de texto no WhatsApp, quem manda é
    a pessoa que clicou), puxando o que já foi coletado (serviço/objetivo/
    prazo — inclusive os dados mais ricos do funil da Renata Rosa quando
    houver) pra puxar a conversa o mais perto possível do fechamento."""
    primeiro_nome = (lead.name or '').strip().split(' ')[0] if lead.name else None
    saudacao = f'Oi, {primeiro_nome}!' if primeiro_nome else 'Oi!'

    funil = getattr(lead, 'funil_rr', None)
    servico = lead.service or (funil.servico_opcao_label if funil else None)
    objetivo = funil.resultado_desejado_texto if funil else None
    prazo = funil.prazo_texto if funil else None

    partes = [f'{saudacao} Aqui é da equipe {empresa.nome}. 😊']
    if servico and objetivo:
        partes.append(f'Vi que você tem interesse em {servico} e quer {objetivo}.')
    elif servico:
        partes.append(f'Vi que você tem interesse em {servico}.')
    elif objetivo:
        partes.append(f'Vi que seu objetivo é: {objetivo}.')
    else:
        partes.append('Vi seu contato por aqui e já quero te ajudar a dar o próximo passo!')

    if prazo:
        partes.append(f'Como você comentou "{prazo}", já separei um horário pra você. ✨')
    else:
        partes.append('Já separei um horário pensando em você. ✨')

    partes.append('Posso confirmar seu agendamento agora?')
    return ' '.join(partes)


@admin_bp.route('/leads/<int:lead_id>', methods=['GET', 'POST'])
@login_required
def lead_detail(lead_id):
    lead = db.get_or_404(Lead, lead_id)

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'update_status':
            lead.status     = request.form.get('status', lead.status)
            lead.updated_at = datetime.utcnow()
            db.session.commit()
            flash('Status atualizado.', 'success')

        elif action == 'add_note':
            note = request.form.get('note', '').strip()
            if note:
                ts = datetime.now().strftime('%d/%m/%Y %H:%M')
                existing = lead.notes or ''
                lead.notes = f"[{ts}] {note}\n{existing}".strip()
                lead.updated_at = datetime.utcnow()
                db.session.commit()
                flash('Anotação adicionada.', 'success')

        elif action == 'update_info':
            lead.name    = request.form.get('name', '').strip() or lead.name
            lead.email   = request.form.get('email', '').strip() or lead.email
            lead.service = request.form.get('service', '').strip() or lead.service
            lead.unit    = request.form.get('unit', '').strip() or lead.unit
            lead.updated_at = datetime.utcnow()
            db.session.commit()
            flash('Informações atualizadas.', 'success')

        elif action == 'update_status_comercial' and rr_funil_ativo(g.empresa) and lead.funil_rr:
            novo_status = request.form.get('status_comercial', '')
            motivo = request.form.get('motivo', '').strip()
            if novo_status in dict(STATUS_COMERCIAL_RR):
                rr_definir_status_comercial(lead.funil_rr, novo_status, forcar=True)
                flash('Status comercial atualizado.', 'success')
            if motivo:
                lead.funil_rr.motivo_nao_convertido = motivo
                db.session.commit()

        elif action == 'vincular_agendamento' and rr_funil_ativo(g.empresa) and lead.funil_rr:
            agendamento_id = request.form.get('agendamento_id', '')
            digits = ''.join(ch for ch in (lead.phone or '') if ch.isdigit())
            cliente_vinculado = tq(Cliente).filter(Cliente.telefone.like(f'%{digits[-8:]}')).first() \
                if len(digits) >= 8 else None
            ag = tq(Agendamento).filter_by(id=agendamento_id).first() if agendamento_id.isdigit() else None
            if ag and cliente_vinculado and ag.cliente_id == cliente_vinculado.id:
                lead.funil_rr.agendamento_vinculado_id = ag.id
                db.session.commit()
                flash('Agendamento vinculado.', 'success')
            else:
                flash('Agendamento inválido — precisa pertencer ao cliente vinculado a este lead.', 'error')

        elif action == 'desvincular_agendamento' and rr_funil_ativo(g.empresa) and lead.funil_rr:
            lead.funil_rr.agendamento_vinculado_id = None
            db.session.commit()
            flash('Vínculo removido.', 'success')

        return redirect(url_for('admin.lead_detail', lead_id=lead.id))

    digits = ''.join(ch for ch in (lead.phone or '') if ch.isdigit())
    cliente_vinculado = None
    if len(digits) >= 8:
        cliente_vinculado = tq(Cliente).filter(
            Cliente.telefone.like(f'%{digits[-8:]}')
        ).first()

    agendamentos_cliente_vinculado = (
        sorted(cliente_vinculado.agendamentos, key=lambda a: a.data, reverse=True)
        if cliente_vinculado else []
    )

    return render_template('admin/lead_detail.html',
        lead=lead, statuses=LEAD_STATUSES, cliente_vinculado=cliente_vinculado,
        mostrar_funil_rr=rr_funil_ativo(g.empresa), status_comercial_opcoes=STATUS_COMERCIAL_RR,
        agendamentos_cliente_vinculado=agendamentos_cliente_vinculado,
        agendamento_status_labels=AGENDAMENTO_STATUS,
        whatsapp_text=_texto_whatsapp_lead(lead, g.empresa))


@admin_bp.route('/leads/<int:lead_id>/fotos/<int:foto_id>')
@login_required
def lead_foto_serve(lead_id, foto_id):
    """Serve o binário de uma foto do funil RN07 — endpoint listado em
    _ADMIN_ONLY_ENDPOINTS (admin/__init__.py), herda a mesma restrição a
    perfil administrador que já protege a tela de Lead inteira."""
    from flask import Response
    foto = db.get_or_404(RenataRosaFunilFoto, foto_id)
    if foto.lead_id != lead_id:
        abort(404)
    resp = Response(foto.dados, mimetype=foto.mime or 'application/octet-stream')
    resp.headers['Cache-Control'] = 'private, max-age=3600'
    return resp


@admin_bp.route('/leads/<int:lead_id>/converter', methods=['POST'])
@login_required
def lead_convert(lead_id):
    lead = db.get_or_404(Lead, lead_id)

    digits = ''.join(ch for ch in (lead.phone or '') if ch.isdigit())
    existing = None
    if len(digits) >= 8:
        existing = tq(Cliente).filter(
            Cliente.telefone.like(f'%{digits[-8:]}')
        ).first()

    ts  = datetime.now().strftime('%d/%m/%Y %H:%M')
    note_prefix = lead.notes or ''

    if existing:
        lead.status     = 'convertido'
        lead.updated_at = datetime.utcnow()
        lead.notes      = f"[{ts}] Vinculado ao cliente #{existing.id} — {existing.nome}\n{note_prefix}".strip()
        db.session.commit()
        flash(f'Telefone já possui cadastro: {existing.nome}. Lead marcado como convertido e vinculado.', 'success')
        return redirect(url_for('admin.cliente_detalhe', cliente_id=existing.id))

    c = Cliente(
        nome             = lead.name or 'Sem nome',
        telefone         = lead.phone,
        email            = lead.email or None,
        como_conheceu    = lead.source_label() or None,
        descricao        = lead.message or None,
    )
    db.session.add(c)

    lead.status     = 'convertido'
    lead.updated_at = datetime.utcnow()
    lead.notes      = f"[{ts}] Convertido em cliente\n{note_prefix}".strip()
    db.session.flush()

    db.session.commit()
    flash('Lead convertido em cliente com sucesso!', 'success')
    return redirect(url_for('admin.cliente_detalhe', cliente_id=c.id))


@admin_bp.route('/leads/<int:lead_id>/delete', methods=['POST'])
@login_required
def lead_delete(lead_id):
    lead = db.get_or_404(Lead, lead_id)
    _soltar_referencias_ia(lead)
    db.session.delete(lead)
    db.session.commit()
    flash('Lead removido.', 'success')
    return redirect(url_for('admin.leads'))


def _soltar_referencias_ia(lead):
    """Solta as referências do atendimento por IA antes de apagar um Lead —
    sem isso o delete falha com violação de FK (leads.id é referenciado por
    atendimento_ia_conversas/eventos, sem ON DELETE SET NULL no banco).
    Conversa é estado ativo (não faz sentido preservar pra um Lead apagado) —
    apaga junto. Evento é log/auditoria — mantém, só solta a FK.

    Ordem importa: atendimento_ia_eventos.conversa_id também referencia
    atendimento_ia_conversas.id, então essa FK precisa ser solta ANTES de
    apagar as conversas — senão o delete da conversa quebra do mesmo jeito
    que o do Lead quebrava (bug real observado em produção)."""
    conversa_ids = [c.id for c in AtendimentoIAConversa.query.filter_by(lead_id=lead.id).all()]
    if conversa_ids:
        AtendimentoIAEvento.query.filter(AtendimentoIAEvento.conversa_id.in_(conversa_ids)) \
            .update({'conversa_id': None}, synchronize_session=False)
    AtendimentoIAEvento.query.filter_by(lead_id=lead.id).update({'lead_id': None}, synchronize_session=False)
    AtendimentoIAConversa.query.filter_by(lead_id=lead.id).delete(synchronize_session=False)
    # Mesmo motivo acima, pro funil bespoke da Renata Rosa (renata_rosa_bot/) —
    # é estado ativo do funil, não faz sentido preservar pra um Lead apagado.
    # Histórico de status (RN15) referencia renata_rosa_funil_leads.id, não
    # leads.id diretamente — precisa ser solto ANTES do funil, mesma ordem
    # já exigida acima pra AtendimentoIAEvento/Conversa.
    funil_rr = RenataRosaFunilLead.query.filter_by(lead_id=lead.id).first()
    if funil_rr:
        RenataRosaFunilStatusHistorico.query.filter_by(funil_lead_id=funil_rr.id) \
            .delete(synchronize_session=False)
    RenataRosaFunilLead.query.filter_by(lead_id=lead.id).delete(synchronize_session=False)
    RenataRosaFunilFoto.query.filter_by(lead_id=lead.id).delete(synchronize_session=False)


def _ignorar_lead(lead, motivo):
    if lead.integracao_id and lead.external_thread_id:
        ja_existe = ContatoIgnorado.query.filter_by(
            empresa_id=lead.empresa_id, canal=lead.integracao.canal,
            external_thread_id=lead.external_thread_id).first()
        if not ja_existe:
            # empresa_id vem explicitamente do lead, não do listener de auto-fill do tenant
            # (g.empresa_id pode não bater com o dono do lead, ex: saas_admin sem tenant fixo)
            db.session.add(ContatoIgnorado(
                empresa_id=lead.empresa_id, canal=lead.integracao.canal,
                external_thread_id=lead.external_thread_id, motivo=motivo,
                criado_por_user_id=current_user.id))
        elif ja_existe.motivo != motivo:
            ja_existe.motivo = motivo
    _soltar_referencias_ia(lead)
    db.session.delete(lead)
    db.session.commit()


@admin_bp.route('/leads/<int:lead_id>/marcar-pessoal', methods=['POST'])
@login_required
def lead_marcar_pessoal(lead_id):
    lead = db.get_or_404(Lead, lead_id)
    _ignorar_lead(lead, 'pessoal')
    flash('Contato marcado como pessoal. Mensagens futuras dessa pessoa não vão gerar Lead até você desfazer isso em Configurar → Contatos ignorados.', 'success')
    return redirect(url_for('admin.leads'))


@admin_bp.route('/leads/<int:lead_id>/marcar-spam', methods=['POST'])
@login_required
def lead_marcar_spam(lead_id):
    lead = db.get_or_404(Lead, lead_id)
    _ignorar_lead(lead, 'spam')
    flash('Lead marcado como spam. Novos contatos dessa mesma pessoa não vão mais gerar Lead até você desfazer isso em Configurar → Contatos ignorados.', 'success')
    return redirect(url_for('admin.leads'))


# ── Users ─────────────────────────────────────────────────────────────────────

@admin_bp.route('/users')
@login_required
def users():
    if current_user.role != 'saas_admin':
        abort(404)
    all_users = User.query.filter_by(role='saas_admin').order_by(User.created_at.desc()).all()
    return render_template('admin/users.html', users=all_users)


@admin_bp.route('/users/new', methods=['GET', 'POST'])
@login_required
def user_new():
    if current_user.role != 'saas_admin':
        abort(404)

    if request.method == 'POST':
        name     = request.form.get('name', '').strip()
        username = request.form.get('username', '').strip()
        email    = request.form.get('email', '').strip()
        phone    = request.form.get('phone', '').strip()
        cpf      = request.form.get('cpf', '').strip()
        password = request.form.get('password', '')
        confirm  = request.form.get('confirm', '')

        requested_role = request.form.get('role', 'saas_admin')
        if requested_role in ('empresa_admin', 'recepcionista'):
            flash('Contas de administrador/recepção de uma empresa são criadas pelo cadastro de Profissionais dela, não por aqui.', 'error')
            return render_template('admin/user_form.html', user=None, roles=ROLES)
        if requested_role == 'profissional':
            flash('Contas de profissional são criadas pelo cadastro de Profissionais, não por aqui.', 'error')
            return render_template('admin/user_form.html', user=None, roles=ROLES)

        error = _validate_user(name, username, email, password, confirm)
        if error:
            flash(error, 'error')
        elif User.query.filter_by(username=username).first():
            flash('Nome de usuário já em uso.', 'error')
        elif User.query.filter_by(email=email).first():
            flash('E-mail já cadastrado.', 'error')
        elif cpf and User.query.filter_by(cpf=cpf).first():
            flash('CPF já cadastrado para outro usuário.', 'error')
        else:
            user = User(name=name, username=username, email=email, phone=phone, cpf=cpf or None)
            user.role = requested_role
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            flash('Usuário criado com sucesso.', 'success')
            return redirect(url_for('admin.users'))

    return render_template('admin/user_form.html', user=None, roles=ROLES)


@admin_bp.route('/users/<int:user_id>/edit', methods=['GET', 'POST'])
@login_required
def user_edit(user_id):
    if current_user.role != 'saas_admin':
        abort(404)
    user = User.query.filter_by(id=user_id, role='saas_admin').first_or_404()

    if request.method == 'POST':
        name     = request.form.get('name', '').strip()
        username = request.form.get('username', '').strip()
        email    = request.form.get('email', '').strip()
        phone    = request.form.get('phone', '').strip()
        cpf      = request.form.get('cpf', '').strip()
        password = request.form.get('password', '')
        confirm  = request.form.get('confirm', '')

        dup_u = User.query.filter(User.username == username, User.id != user_id).first()
        dup_e = User.query.filter(User.email == email,    User.id != user_id).first()
        dup_c = cpf and User.query.filter(User.cpf == cpf, User.id != user_id).first()

        if not all([name, username, email]):
            flash('Nome, usuário e e-mail são obrigatórios.', 'error')
        elif dup_u:
            flash('Nome de usuário já em uso.', 'error')
        elif dup_e:
            flash('E-mail já cadastrado.', 'error')
        elif dup_c:
            flash('CPF já cadastrado para outro usuário.', 'error')
        else:
            requested_role = request.form.get('role', user.role)
            if requested_role in ('empresa_admin', 'recepcionista', 'profissional'):
                flash('Contas de empresa/profissional são gerenciadas pelo cadastro de Profissionais dela, não por aqui.', 'error')
                return render_template('admin/user_form.html', user=user, roles=ROLES)

            user.name     = name
            user.username = username
            user.email    = email
            user.phone    = phone
            user.cpf      = cpf or None
            user.role     = requested_role
            if password:
                if password != confirm:
                    flash('As senhas não coincidem.', 'error')
                    return render_template('admin/user_form.html', user=user)
                if len(password) < 6:
                    flash('Senha deve ter pelo menos 6 caracteres.', 'error')
                    return render_template('admin/user_form.html', user=user, roles=ROLES)
                user.set_password(password)
            db.session.commit()
            flash('Usuário atualizado.', 'success')
            return redirect(url_for('admin.users'))

    return render_template('admin/user_form.html', user=user, roles=ROLES)


@admin_bp.route('/users/<int:user_id>/delete', methods=['POST'])
@login_required
def user_delete(user_id):
    if current_user.role != 'saas_admin':
        abort(404)
    user = User.query.filter_by(id=user_id, role='saas_admin').first_or_404()
    if user.id == current_user.id:
        flash('Você não pode remover sua própria conta.', 'error')
    else:
        db.session.delete(user)
        db.session.commit()
        flash('Usuário removido.', 'success')
    return redirect(url_for('admin.users'))


def _validate_user(name, username, email, password, confirm):
    if not all([name, username, email, password]):
        return 'Preencha todos os campos obrigatórios.'
    if password != confirm:
        return 'As senhas não coincidem.'
    if len(password) < 6:
        return 'A senha deve ter pelo menos 6 caracteres.'
    return None


# ── Metrics ───────────────────────────────────────────────────────────────────

@admin_bp.route('/metrics')
@login_required
def metrics():
    today  = datetime.utcnow().date()
    since  = datetime.utcnow() - timedelta(days=29)

    views_30d_list = PageView.query.filter(PageView.created_at >= since).all()
    views_30d  = len(views_30d_list)
    unique_30d = len(set(pv.ip_hash for pv in views_30d_list))

    views_total  = PageView.query.count()
    unique_total = db.session.query(db.func.count(db.distinct(PageView.ip_hash))).scalar() or 0

    leads_total    = tq(Lead).count()
    leads_30d_list = tq(Lead).filter(Lead.created_at >= since).all()
    leads_30d      = len(leads_30d_list)
    conversion     = round(leads_30d / unique_30d * 100, 1) if unique_30d else 0

    # Daily chart
    views_by_day = defaultdict(int)
    for pv in views_30d_list:
        views_by_day[pv.created_at.date()] += 1
    leads_by_day = defaultdict(int)
    for lead in leads_30d_list:
        leads_by_day[lead.created_at.date()] += 1

    daily_labels, daily_views, daily_leads = [], [], []
    for i in range(29, -1, -1):
        day = today - timedelta(days=i)
        daily_labels.append(day.strftime('%d/%m'))
        daily_views.append(views_by_day.get(day, 0))
        daily_leads.append(leads_by_day.get(day, 0))

    # Devices
    device_counts = defaultdict(int)
    for pv in views_30d_list:
        device_counts[pv.device or 'desktop'] += 1

    # Traffic sources
    ref_counts = defaultdict(int)
    for pv in views_30d_list:
        if pv.referrer:
            ref_counts[pv.referrer] += 1
    top_refs = sorted(ref_counts.items(), key=lambda x: x[1], reverse=True)[:8]

    # Peak hours
    hour_counts = [0] * 24
    for pv in views_30d_list:
        hour_counts[pv.created_at.hour] += 1

    # Lead breakdowns
    sources_dict  = dict(LEAD_SOURCES)
    statuses_dict = dict(LEAD_STATUSES)

    _eid_m = g.get('empresa_id')
    _el = (Lead.empresa_id == _eid_m,) if _eid_m else ()
    lead_src = db.session.query(Lead.source, db.func.count()).filter(*_el).group_by(Lead.source).all()
    lead_sts = db.session.query(Lead.status, db.func.count()).filter(*_el).group_by(Lead.status).all()
    lead_svc = (db.session.query(Lead.service, db.func.count())
                .filter(Lead.service.isnot(None), Lead.service != '', *_el)
                .group_by(Lead.service)
                .order_by(db.func.count().desc()).all())

    SERVICE_LABELS = {
        'mechas': 'Mechas / Balayage', 'correcao': 'Correção de Cor',
        'coloracao': 'Coloração Global', 'reconstrucao': 'Reconstrução Capilar',
        'corte': 'Corte Feminino', 'outro': 'Outro',
    }

    return render_template('admin/metrics.html',
        views_30d=views_30d, unique_30d=unique_30d,
        views_total=views_total, unique_total=unique_total,
        leads_total=leads_total, leads_30d=leads_30d, conversion=conversion,
        daily_labels=json.dumps(daily_labels),
        daily_views=json.dumps(daily_views),
        daily_leads=json.dumps(daily_leads),
        device_labels=json.dumps([{'mobile':'Mobile','tablet':'Tablet','desktop':'Desktop'}.get(k,k) for k in device_counts]),
        device_data=json.dumps(list(device_counts.values())),
        top_refs=top_refs,
        hour_counts=json.dumps(hour_counts),
        lead_src_labels=json.dumps([sources_dict.get(s, s) for s, _ in lead_src]),
        lead_src_data=json.dumps([c for _, c in lead_src]),
        lead_sts_labels=json.dumps([statuses_dict.get(s, s) for s, _ in lead_sts]),
        lead_sts_data=json.dumps([c for _, c in lead_sts]),
        lead_svc=[(SERVICE_LABELS.get(s, s), c) for s, c in lead_svc],
    )


_DEFAULT_BIRTHDAY_MSG = (
    'Olá {nome}! 🎂 Feliz aniversário! '
    'O Studio Renata Rosa deseja a você um dia repleto de alegria e realizações. '
    'Com carinho, Renata Rosa. 💛'
)

_DEFAULT_CONFIRMACAO_MSG = (
    'Olá, {nome}! Confirmando seu agendamento na {empresa} no dia {data} às {hora} ({servico}). '
    'Para confirmar sua presença, responda SIM. Para cancelar, responda NÃO.'
)

_TOKENS_CONFIRMACAO = ['nome', 'empresa', 'data', 'hora', 'servico']


def _tokens_no_texto(texto):
    """Tokens {nome}/{empresa}/{data}/{hora}/{servico} presentes no texto,
    na ordem da primeira aparição (determina a ordem dos {{n}} do Message
    Template na Meta)."""
    padrao = re.compile(r'\{(' + '|'.join(_TOKENS_CONFIRMACAO) + r')\}')
    vistos = []
    for m in padrao.finditer(texto):
        tok = m.group(1)
        if tok not in vistos:
            vistos.append(tok)
    return vistos


def _get_setting(key, default=''):
    return get_setting(key, default)


def _save_setting(key, value):
    save_setting(key, value)


# ── Configurações ─────────────────────────────────────────────────────────────

_LOGO_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg'}


@admin_bp.route('/configuracoes', methods=['GET', 'POST'])
@login_required
def configuracoes():
    empresa = g.get('empresa')

    if request.method == 'POST':
        section = request.form.get('section', '')

        if section == 'empresa' and empresa:
            nome = request.form.get('nome', '').strip()
            if nome:
                empresa.nome = nome

            whatsapp_automacao = request.form.get('whatsapp_automacao', '').strip()
            empresa.whatsapp_automacao = whatsapp_automacao or None
            whatsapp_humano = request.form.get('whatsapp_humano', '').strip()
            empresa.whatsapp_humano = whatsapp_humano or None
            website = request.form.get('website', '').strip()
            empresa.website = website or None

            logo_file = request.files.get('logo')
            if logo_file and logo_file.filename:
                if empresa.plano not in ('trial', 'free'):
                    ext = os.path.splitext(secure_filename(logo_file.filename))[1].lower()
                    if ext in _LOGO_EXTS:
                        empresa.logo_data = logo_file.read()
                        empresa.logo_mime = logo_file.mimetype or 'application/octet-stream'
                    else:
                        flash('Formato não suportado. Use JPG, PNG, WebP, GIF ou SVG.', 'error')
                        return redirect(url_for('admin.configuracoes'))
                else:
                    flash('Upload de logomarca disponível apenas nos planos pagos.', 'error')
                    return redirect(url_for('admin.configuracoes'))

            db.session.commit()
            flash('Dados da empresa atualizados.', 'success')

        elif section == 'aniversario':
            msg = request.form.get('birthday_message', '').strip()
            if msg:
                _save_setting('birthday_message', msg[:200])
            flash('Configurações salvas com sucesso.', 'success')

        elif section == 'confirmacao_whatsapp':
            texto = request.form.get('confirmacao_message', '').strip()
            if not texto:
                flash('Informe o texto da mensagem de confirmação.', 'error')
                return redirect(url_for('admin.configuracoes'))

            integ = tq(IntegracaoMeta).filter_by(canal='whatsapp', status='conectado').first()
            if not integ or not integ.waba_id:
                flash('Conecte o WhatsApp em Integrações antes de configurar a confirmação de presença.', 'error')
                return redirect(url_for('admin.configuracoes'))

            tokens = _tokens_no_texto(texto)
            corpo = texto
            for i, tok in enumerate(tokens, start=1):
                corpo = corpo.replace('{' + tok + '}', '{{' + str(i) + '}}')
            exemplos_map = {
                'nome': 'Maria', 'empresa': (empresa.nome if empresa else 'Studio'),
                'data': '15/03', 'hora': '14:00', 'servico': 'Corte de Cabelo',
            }
            exemplo = [exemplos_map[tok] for tok in tokens]

            import lembrete_confirmacao
            try:
                token_acesso = decrypt_token(integ.access_token_enc)
                status, meta_id = meta_client.submeter_template_whatsapp(
                    integ.waba_id, integ.confirmacao_template_meta_id,
                    lembrete_confirmacao.TEMPLATE_NOME, lembrete_confirmacao.TEMPLATE_IDIOMA,
                    corpo, exemplo, token_acesso)
            except Exception as e:
                flash(f'Não foi possível enviar o template para aprovação da Meta: {e}', 'error')
                return redirect(url_for('admin.configuracoes'))

            integ.confirmacao_template_texto      = texto
            integ.confirmacao_template_params     = json.dumps(tokens)
            integ.confirmacao_template_meta_id    = meta_id
            integ.confirmacao_template_status     = status
            integ.confirmacao_template_motivo     = None
            integ.confirmacao_template_enviado_em = datetime.utcnow()
            db.session.commit()
            flash('Mensagem enviada para aprovação da Meta. A confirmação automática passa a valer depois de aprovada.', 'success')

        return redirect(url_for('admin.configuracoes'))

    birthday_message  = _get_setting('birthday_message', _DEFAULT_BIRTHDAY_MSG)
    logo_habilitado   = empresa and empresa.plano not in ('trial', 'free')
    integracao_whatsapp = tq(IntegracaoMeta).filter_by(canal='whatsapp', status='conectado').first()
    confirmacao_template_texto  = (integracao_whatsapp.confirmacao_template_texto if integracao_whatsapp else None) \
        or _DEFAULT_CONFIRMACAO_MSG
    confirmacao_template_status = integracao_whatsapp.confirmacao_template_status if integracao_whatsapp else None
    confirmacao_template_motivo = integracao_whatsapp.confirmacao_template_motivo if integracao_whatsapp else None

    return render_template('admin/configuracoes.html',
        birthday_message=birthday_message,
        logo_habilitado=logo_habilitado,
        integracao_whatsapp=integracao_whatsapp,
        confirmacao_template_texto=confirmacao_template_texto,
        confirmacao_template_status=confirmacao_template_status,
        confirmacao_template_motivo=confirmacao_template_motivo,
    )


# ── Integrações (Meta: WhatsApp/Instagram/Messenger) ───────────────────────────

def _meta_state_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='integracoes-meta')


@admin_bp.route('/integracoes')
@login_required
def integracoes():
    conexoes = {c.canal: c for c in tq(IntegracaoMeta).filter_by(status='conectado').all()}
    contas_ads = tq(IntegracaoMetaAds).filter_by(status='conectado').all()
    empresa = g.get('empresa')
    return render_template('admin/integracoes.html', canais=META_CANAIS, conexoes=conexoes,
                            meta_configurado=meta_client.configurado(), contas_ads=contas_ads,
                            base_domain=BASE_DOMAIN,
                            atendimento_ia_disponivel=ia_disponivel(empresa),
                            atendimento_ia_plano_pro=bool(empresa) and empresa.plano_familia in ('pro', 'black'))


@admin_bp.route('/atendimento-ia', methods=['GET', 'POST'])
@login_required
def atendimento_ia():
    empresa = g.get('empresa')
    if not empresa or empresa.plano_familia not in ('pro', 'black'):
        abort(404)

    if request.method == 'POST':
        section = request.form.get('section', '')
        if section == 'toggle':
            empresa.atendimento_ia_ativo = 'atendimento_ia_ativo' in request.form
            db.session.commit()
            flash('Atendimento por IA ' + ('ativado.' if empresa.atendimento_ia_ativo else 'desativado.'), 'success')
        elif section == 'menu':
            atualizar_opcoes(empresa, request.form)
            flash('Menu atualizado.', 'success')
        elif section == 'informacoes':
            atualizar_info(empresa, request.form)
            flash('Informações do estabelecimento atualizadas.', 'success')
        elif section == 'funil_rr_toggle':
            # Guarda server-side restrita ao slug — defesa em profundidade além
            # do guard no template (empresa.slug pode ser checado no form, mas
            # nunca confiar só no frontend pra esconder um recurso bespoke).
            if empresa.slug == 'renatarosa':
                empresa.funil_qualificacao_rr_ativo = 'funil_qualificacao_rr_ativo' in request.form
                db.session.commit()
                flash('Funil de qualificação ' +
                      ('ativado.' if empresa.funil_qualificacao_rr_ativo else 'desativado.'), 'success')
        elif section == 'funil_rr_menu':
            if empresa.slug == 'renatarosa':
                rr_atualizar_opcoes(empresa, request.form)
                flash('Menu do funil de qualificação atualizado.', 'success')
        return redirect(url_for('admin.atendimento_ia'))

    menu_config = get_or_create_menu_config(empresa)
    info = get_or_create_info(empresa)
    tem_whatsapp_conectado = tq(IntegracaoMeta).filter_by(canal='whatsapp', status='conectado').first() is not None
    rr_menu_config = rr_get_or_create_menu_config(empresa) if empresa.slug == 'renatarosa' else None
    return render_template('admin/atendimento_ia.html', empresa=empresa, menu_config=menu_config, info=info,
                            tem_whatsapp_conectado=tem_whatsapp_conectado, rr_menu_config=rr_menu_config)


@admin_bp.route('/integracoes/meta/conectar/<canal>')
@login_required
def integracoes_meta_conectar(canal):
    if canal not in dict(META_CANAIS):
        abort(404)
    if not meta_client.configurado():
        flash('Integração com a Meta ainda não configurada. Fale com o suporte.', 'error')
        return redirect(url_for('admin.integracoes'))

    state = _meta_state_serializer().dumps({'empresa_id': g.empresa_id, 'canal': canal})
    return redirect(meta_client.oauth_dialog_url(canal, state))


@admin_bp.route('/integracoes/meta/callback')
@login_required
def integracoes_meta_callback():
    erro = request.args.get('error_description') or request.args.get('error')
    if erro:
        flash(f'Conexão cancelada: {erro}', 'error')
        return redirect(url_for('admin.integracoes'))

    state = request.args.get('state', '')
    try:
        dados = _meta_state_serializer().loads(state, max_age=600)
    except (BadSignature, SignatureExpired):
        flash('Sessão de conexão expirada ou inválida. Tente novamente.', 'error')
        return redirect(url_for('admin.integracoes'))

    if dados.get('empresa_id') != g.empresa_id:
        abort(403)
    canal = dados.get('canal')

    code = request.args.get('code')
    if not code:
        flash('Autorização da Meta incompleta.', 'error')
        return redirect(url_for('admin.integracoes'))

    try:
        token = meta_client.trocar_code_por_token(code)
    except Exception as e:
        flash(f'Não foi possível concluir a conexão: {e}', 'error')
        return redirect(url_for('admin.integracoes'))

    # A conta de anúncios usa a mesma META_REDIRECT_URI (evita cadastrar uma
    # segunda Redirect URI no App da Meta) — o canal vem do 'state' assinado,
    # não da URL, então despachamos aqui em vez de num endpoint próprio.
    if canal == 'ads':
        return _concluir_conexao_meta_ads(token)

    try:
        ativos = meta_client.listar_ativos(canal, token)
    except Exception as e:
        flash(f'Não foi possível concluir a conexão: {e}', 'error')
        return redirect(url_for('admin.integracoes'))

    if not ativos:
        flash('Nenhuma conta elegível encontrada para conectar nesse canal.', 'error')
        return redirect(url_for('admin.integracoes'))

    token_enc = encrypt_token(token)
    conflito = False
    for ativo in ativos:
        integ = IntegracaoMeta.query.filter_by(
            canal=canal, identificador_externo=ativo['identificador_externo']).first()
        if integ and integ.empresa_id != g.empresa_id:
            conflito = True
            continue
        if not integ:
            integ = IntegracaoMeta(canal=canal, identificador_externo=ativo['identificador_externo'])
            db.session.add(integ)
        integ.empresa_id = g.empresa_id
        integ.nome_conta = ativo['nome_conta']
        integ.numero_whatsapp = ativo.get('numero_whatsapp')
        integ.waba_id = ativo.get('waba_id')
        # Messenger/Instagram exigem o Page Access Token (retornado por conta em
        # /me/accounts) para o Send API — o token de usuário trocado acima só
        # serve para listar as contas, não para enviar mensagens em nome delas.
        integ.access_token_enc = encrypt_token(ativo['access_token']) if ativo.get('access_token') else token_enc
        integ.status = 'conectado'
        integ.conectado_em = datetime.utcnow()
        integ.conectado_por_user_id = current_user.id

        # Sem isso a Página nunca recebe eventos de webhook, mesmo com os
        # campos configurados no nível do App.
        if canal in ('messenger', 'instagram'):
            current_app.logger.warning(
                'assinar_pagina: canal=%s page_id=%s tem_access_token=%s',
                canal, ativo.get('page_id'), bool(ativo.get('access_token')))
            if ativo.get('page_id') and ativo.get('access_token'):
                try:
                    resultado = meta_client.assinar_pagina(ativo['page_id'], ativo['access_token'])
                    current_app.logger.warning('assinar_pagina OK: %s', resultado)
                except Exception:
                    current_app.logger.exception('Falha ao assinar página %s nos webhooks', ativo.get('page_id'))
                    flash('Conta conectada, mas houve falha ao ativar o recebimento automático de mensagens. '
                          'Fale com o suporte se as mensagens não aparecerem como Leads.', 'error')

                # A conta profissional do Instagram é um nó separado da Página no
                # Graph API — assinar a Página não garante que a própria conta do
                # Instagram esteja assinada nos webhooks de mensagens.
                if canal == 'instagram':
                    try:
                        resultado_ig = meta_client.assinar_pagina(
                            ativo['identificador_externo'], ativo['access_token'])
                        current_app.logger.warning('assinar_pagina (conta IG) OK: %s', resultado_ig)
                    except Exception:
                        current_app.logger.exception(
                            'Falha ao assinar conta do Instagram %s nos webhooks', ativo.get('identificador_externo'))
    db.session.commit()

    if conflito:
        flash('Uma das contas já está conectada a outra empresa e foi ignorada.', 'error')
    else:
        flash('Conta conectada com sucesso.', 'success')
    return redirect(url_for('admin.integracoes'))


@admin_bp.route('/integracoes/meta/desconectar/<int:integracao_id>', methods=['POST'])
@login_required
def integracoes_meta_desconectar(integracao_id):
    integ = tq(IntegracaoMeta).filter_by(id=integracao_id).first()
    if not integ:
        abort(404)
    # Marca como desconectado em vez de apagar a linha: Leads já capturados
    # referenciam integracao_id via FK, e apagar quebraria essa referência
    # (e perderia o histórico de qual conexão originou cada Lead).
    integ.status = 'desconectado'
    db.session.commit()
    flash('Conta desconectada.', 'success')
    return redirect(url_for('admin.integracoes'))


# ── Integrações (Meta Ads: gasto/atribuição de campanhas) ─────────────────────

@admin_bp.route('/integracoes/meta-ads/conectar')
@login_required
def integracoes_meta_ads_conectar():
    if not meta_client.configurado():
        flash('Integração com a Meta ainda não configurada. Fale com o suporte.', 'error')
        return redirect(url_for('admin.integracoes'))
    state = _meta_state_serializer().dumps({'empresa_id': g.empresa_id, 'canal': 'ads'})
    return redirect(meta_client.oauth_dialog_url('ads', state))


def _concluir_conexao_meta_ads(token):
    """Continuação de integracoes_meta_callback() para canal='ads' — sem rota
    própria porque a Meta sempre redireciona para META_REDIRECT_URI, e essa
    variável já aponta para o callback dos canais de mensagem."""
    try:
        contas = meta_client.listar_contas_anuncio(token)
    except Exception as e:
        flash(f'Não foi possível concluir a conexão: {e}', 'error')
        return redirect(url_for('admin.integracoes'))

    if not contas:
        flash('Nenhuma conta de anúncios encontrada para essa conta da Meta.', 'error')
        return redirect(url_for('admin.integracoes'))

    conflito = False
    for conta in contas:
        integ = IntegracaoMetaAds.query.filter_by(ad_account_id=conta['identificador_externo']).first()
        if integ and integ.empresa_id != g.empresa_id:
            conflito = True
            continue
        if not integ:
            integ = IntegracaoMetaAds(ad_account_id=conta['identificador_externo'])
            db.session.add(integ)
        integ.empresa_id = g.empresa_id
        integ.nome_conta = conta['nome_conta']
        integ.access_token_enc = encrypt_token(token)
        integ.status = 'conectado'
        integ.conectado_em = datetime.utcnow()
        integ.conectado_por_user_id = current_user.id
    db.session.commit()

    from meta_ads_sync import sincronizar_conta_ads
    falha_sync = False
    total_linhas = 0
    for integ in IntegracaoMetaAds.query.filter_by(empresa_id=g.empresa_id, status='conectado').all():
        try:
            total_linhas += sincronizar_conta_ads(integ)
        except Exception:
            falha_sync = True
            current_app.logger.exception('Falha na primeira sincronização da conta de anúncios %s', integ.id)

    if conflito:
        flash('Uma das contas já está conectada a outra empresa e foi ignorada.', 'error')
    elif falha_sync:
        flash('Conta de anúncios conectada, mas a primeira sincronização falhou. Tente "Sincronizar agora" na tela de Integrações.', 'error')
    elif total_linhas == 0:
        flash('Conta de anúncios conectada. A sincronização não retornou nenhum dado de gasto para os últimos 30 dias.', 'success')
    else:
        flash(f'Conta de anúncios conectada e sincronizada ({total_linhas} linha(s) de gasto).', 'success')
    return redirect(url_for('admin.integracoes'))


@admin_bp.route('/integracoes/meta-ads/<int:integracao_id>/sincronizar', methods=['POST'])
@login_required
def integracoes_meta_ads_sincronizar(integracao_id):
    integ = tq(IntegracaoMetaAds).filter_by(id=integracao_id).first()
    if not integ:
        abort(404)
    from meta_ads_sync import sincronizar_conta_ads
    try:
        total_linhas = sincronizar_conta_ads(integ)
        if total_linhas == 0:
            flash('Sincronizado, mas a API da Meta não retornou nenhum dado de gasto para os últimos 30 dias.', 'success')
        else:
            flash(f'Sincronizado com sucesso ({total_linhas} linha(s) de gasto).', 'success')
    except Exception as e:
        flash(f'Falha ao sincronizar: {e}', 'error')
    return redirect(url_for('admin.integracoes'))


@admin_bp.route('/integracoes/meta-ads/<int:integracao_id>/desconectar', methods=['POST'])
@login_required
def integracoes_meta_ads_desconectar(integracao_id):
    integ = tq(IntegracaoMetaAds).filter_by(id=integracao_id).first()
    if not integ:
        abort(404)
    integ.status = 'desconectado'
    db.session.commit()
    flash('Conta de anúncios desconectada.', 'success')
    return redirect(url_for('admin.integracoes'))


@admin_bp.route('/contatos-ignorados')
@login_required
def contatos_ignorados():
    ignorados = tq(ContatoIgnorado).order_by(ContatoIgnorado.criado_em.desc()).all()
    return render_template('admin/contatos_ignorados.html', ignorados=ignorados)


@admin_bp.route('/contatos-ignorados/<int:id>/remover', methods=['POST'])
@login_required
def contato_ignorado_remover(id):
    c = tq(ContatoIgnorado).filter_by(id=id).first()
    if not c:
        abort(404)
    db.session.delete(c)
    db.session.commit()
    flash('Contato removido da lista de ignorados — mensagens futuras voltam a gerar Lead.', 'success')
    return redirect(url_for('admin.contatos_ignorados'))


# ── Themes ────────────────────────────────────────────────────────────────────

@admin_bp.route('/themes')
@login_required
def themes():
    active = get_setting('active_theme', 'default')
    return render_template('admin/themes.html', themes=THEMES, active=active)


@admin_bp.route('/themes/set', methods=['POST'])
@login_required
def theme_set():
    key = request.form.get('theme', 'default')
    if key not in THEMES:
        key = 'default'
    save_setting('active_theme', key)
    flash(f'Tema "{THEMES[key]["name"]}" ativado.', 'success')
    return redirect(url_for('admin.themes'))


# ── Serviços ──────────────────────────────────────────────────────────────────

@admin_bp.route('/servicos')
@login_required
def servicos():
    q      = request.args.get('q', '').strip()
    cat_id = request.args.get('categoria', '')
    query  = tq(Servico)
    if q:
        query = query.filter(Servico.nome.ilike(f'%{q}%'))
    if cat_id:
        try: query = query.filter_by(categoria_id=int(cat_id))
        except ValueError: pass
    all_servicos = query.order_by(Servico.nome).all()
    cats         = tq(Categoria).filter_by(ativo=True).order_by(Categoria.nome).all()
    return render_template('admin/servicos.html',
        servicos=all_servicos, categorias=cats, q=q, cat_id=cat_id)


@admin_bp.route('/servicos/importar-csv', methods=['GET', 'POST'])
@login_required
def servicos_importar_csv():
    import io, csv as csv_mod, re, unicodedata
    from decimal import Decimal, InvalidOperation

    if request.method == 'GET':
        return render_template('admin/servicos_importar.html')

    arquivo = request.files.get('arquivo')
    if not arquivo or not arquivo.filename:
        flash('Selecione um arquivo CSV.', 'error')
        return render_template('admin/servicos_importar.html')

    modo_duplicata = request.form.get('modo_duplicata', 'pular')

    try:
        raw = arquivo.read()
        try:
            texto = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            texto = raw.decode('latin-1')

        sample = texto[:2048]
        delimitador = ';' if sample.count(';') >= sample.count(',') else ','
        reader = csv_mod.DictReader(io.StringIO(texto), delimiter=delimitador)
        headers = reader.fieldnames or []

        def _norm(s):
            s = s.strip().strip('"').lower()
            s = unicodedata.normalize('NFD', s)
            return ''.join(c for c in s if unicodedata.category(c) != 'Mn')

        norm_map = {_norm(h): h for h in headers}

        def get_col(row, *keys):
            for k in keys:
                orig = norm_map.get(_norm(k))
                if orig:
                    val = (row.get(orig) or '').strip().strip('"')
                    if val:
                        return val
            return ''

        def parse_decimal(s):
            s = s.strip().replace('.', '').replace(',', '.')
            try:
                return Decimal(s)
            except InvalidOperation:
                return Decimal('0')

        def parse_tempo(s):
            s = s.strip().lower()
            h = m = 0
            mh = re.search(r'(\d+)\s*h', s)
            mm = re.search(r'h\s*(\d+)$', s) or re.search(r'(\d+)\s*min', s)
            if mh:
                h = int(mh.group(1))
            if mm:
                m = int(mm.group(1))
            return max(0, h), min(59, max(0, m))

        # Cache de categorias para evitar queries repetidas
        cat_cache = {}

        def get_or_create_cat(nome_cat):
            if not nome_cat:
                return None
            key = nome_cat.strip().lower()
            if key in cat_cache:
                return cat_cache[key]
            cat = tq(Categoria).filter(Categoria.nome.ilike(nome_cat.strip())).first()
            if not cat:
                cat = Categoria(nome=nome_cat.strip(), ativo=True)
                db.session.add(cat)
                db.session.flush()
            cat_cache[key] = cat.id
            return cat.id

        criados = atualizados = pulados = 0
        erros = []

        for i, row in enumerate(reader, start=2):
            nome = get_col(row, 'Nome', 'name', 'servico', 'serviço', 'descricao', 'descrição')
            if not nome:
                erros.append(f'Linha {i}: nome vazio (ignorada).')
                continue

            existente = tq(Servico).filter(Servico.nome.ilike(nome)).first()

            if existente and modo_duplicata == 'pular':
                pulados += 1
                continue

            s = existente or Servico()

            cat_id   = get_or_create_cat(get_col(row, 'Categoria', 'category', 'cat'))
            preco    = get_col(row, 'Preço', 'Preco', 'price', 'valor')
            comissao = get_col(row, 'Comissão', 'Comissao', 'comission')
            tempo    = get_col(row, 'Tempo', 'Duração', 'Duracao', 'duration', 'time')
            h, m     = parse_tempo(tempo) if tempo else (1, 0)

            s.nome            = nome[:100]
            s.categoria_id    = cat_id
            s.preco           = parse_decimal(preco) if preco else None
            s.comissao_valor  = parse_decimal(comissao) if comissao else None
            s.comissao_tipo   = '%'
            s.duracao_horas   = h
            s.duracao_minutos = m
            s.ativo           = True

            if not existente:
                db.session.add(s)
                criados += 1
            else:
                atualizados += 1

        db.session.commit()

        resumo = f'{criados} criado(s), {atualizados} atualizado(s), {pulados} pulado(s).'
        flash(f'Importação concluída: {resumo}', 'success')
        for e in erros[:10]:
            flash(e, 'warning')
        if len(erros) > 10:
            flash(f'... e mais {len(erros) - 10} linha(s) com erro omitida(s).', 'warning')

        return redirect(url_for('admin.servicos'))

    except Exception as exc:
        db.session.rollback()
        flash(f'Erro ao processar o arquivo: {exc}', 'error')
        return render_template('admin/servicos_importar.html')


@admin_bp.route('/servicos/novo', methods=['GET', 'POST'])
@login_required
def servico_novo():
    if request.method == 'POST':
        s = _build_servico(Servico())
        if s:
            db.session.add(s)
            db.session.commit()
            flash('Serviço cadastrado com sucesso.', 'success')
            return redirect(url_for('admin.servico_detalhe', servico_id=s.id))
    cats  = tq(Categoria).filter_by(ativo=True).order_by(Categoria.nome).all()
    profs = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()
    return render_template('admin/servico_form.html', s=None, categorias=cats, profissionais=profs)


@admin_bp.route('/servicos/<int:servico_id>', methods=['GET', 'POST'])
@login_required
def servico_detalhe(servico_id):
    s = db.get_or_404(Servico, servico_id)
    if request.method == 'POST':
        if request.form.get('action') == 'excluir':
            if not is_administrador():
                abort(403)
            db.session.delete(s)
            db.session.commit()
            flash('Serviço excluído.', 'success')
            return redirect(url_for('admin.servicos'))
        if _build_servico(s):
            db.session.commit()
            flash('Serviço atualizado com sucesso.', 'success')
            return redirect(url_for('admin.servico_detalhe', servico_id=s.id))
    cats  = tq(Categoria).filter_by(ativo=True).order_by(Categoria.nome).all()
    profs = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()
    return render_template('admin/servico_form.html', s=s, categorias=cats, profissionais=profs)


def _parse_valor_br(texto, default=''):
    """Normaliza um valor monetário digitado em formato brasileiro
    ('1.234,56') para o formato aceito por Decimal()/float() ('1234.56').

    Bug corrigido: fazer só `.replace(',', '.')` (sem antes remover o ponto
    de milhar) transforma '1.234,56' em '1.234.56' — dois pontos, que
    Decimal()/float() rejeitam como 'Dados inválidos'. Só acontecia em
    valores >= 1000, por isso passava despercebido em testes manuais com
    valores pequenos. Sem vírgula, o texto é devolvido como veio (pode já
    estar em formato decimal puro, ex: um campo calculado em JS)."""
    s = (texto or '').strip()
    if not s:
        return default
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    return s


def _build_servico(s):
    nome = request.form.get('nome', '').strip()
    if not nome:
        flash('Nome do serviço é obrigatório.', 'error')
        return None

    def _float(field):
        try: return float(_parse_valor_br(request.form.get(field, ''))) or None
        except (ValueError, AttributeError): return None

    def _int(field, default=0):
        try: return int(request.form.get(field, default))
        except (ValueError, TypeError): return default

    s.nome              = nome
    s.descricao         = request.form.get('descricao', '').strip() or None
    s.imagem_url        = request.form.get('imagem_url', '').strip() or None
    s.preco             = _float('preco')
    s.duracao_horas     = _int('duracao_horas', 1)
    s.duracao_minutos   = _int('duracao_minutos', 0)
    s.comissao_valor    = _float('comissao_valor')
    s.comissao_tipo     = request.form.get('comissao_tipo', '%')
    s.recorrencia_dias  = _int('recorrencia_dias', 0)
    cat_id = request.form.get('categoria_id', '')
    s.categoria_id      = int(cat_id) if cat_id else None
    s.exibir_preco_online = bool(request.form.get('exibir_preco_online'))
    s.agendamentos_simult = bool(request.form.get('agendamentos_simult'))
    s.restricao_horario   = request.form.get('restricao_horario', 'sempre')
    s.ativo               = not bool(request.form.get('inativo'))
    s.updated_at          = datetime.utcnow()

    ids = [int(x) for x in request.form.getlist('profissionais_adicionais') if x.isdigit()]
    s.profissionais_adicionais = tq(Profissional).filter(Profissional.id.in_(ids)).all() if ids else []
    return s


# ── Categorias ────────────────────────────────────────────────────────────────

@admin_bp.route('/categorias', methods=['GET', 'POST'])
@login_required
def categorias():
    if request.method == 'POST':
        action  = request.form.get('action')
        cat_id  = request.form.get('id', '')
        nome    = request.form.get('nome', '').strip()
        descr   = request.form.get('descricao', '').strip() or None

        if action == 'save':
            if not nome:
                flash('Nome é obrigatório.', 'error')
            elif cat_id:
                c = db.get_or_404(Categoria, int(cat_id))
                c.nome, c.descricao = nome, descr
                db.session.commit()
                flash('Categoria atualizada.', 'success')
            else:
                db.session.add(Categoria(nome=nome, descricao=descr))
                db.session.commit()
                flash('Categoria criada.', 'success')

        elif action == 'delete' and cat_id:
            if not is_administrador():
                abort(403)
            c = db.get_or_404(Categoria, int(cat_id))
            if c.servicos or c.profissionais:
                flash('Categoria está em uso e não pode ser excluída.', 'error')
            else:
                db.session.delete(c)
                db.session.commit()
                flash('Categoria excluída.', 'success')

        elif action == 'toggle' and cat_id:
            c = db.get_or_404(Categoria, int(cat_id))
            c.ativo = not c.ativo
            db.session.commit()

        return redirect(url_for('admin.categorias'))

    all_cats = tq(Categoria).order_by(Categoria.nome).all()
    return render_template('admin/categorias.html', categorias=all_cats)


# ── Produtos ──────────────────────────────────────────────────────────────────

@admin_bp.route('/produtos')
@login_required
def produtos():
    q      = request.args.get('q', '').strip()
    cat_id = request.args.get('categoria', '')
    query  = tq(Produto)
    if q:
        query = query.filter(Produto.nome.ilike(f'%{q}%'))
    if cat_id:
        try: query = query.filter_by(categoria_id=int(cat_id))
        except ValueError: pass
    all_produtos = query.order_by(Produto.nome).all()
    cats         = tq(CategoriaProduto).filter_by(ativo=True).order_by(CategoriaProduto.nome).all()
    return render_template('admin/produtos.html',
        produtos=all_produtos, categorias=cats, q=q, cat_id=cat_id)


@admin_bp.route('/produtos/novo', methods=['GET', 'POST'])
@login_required
def produto_novo():
    if request.method == 'POST':
        p = _build_produto(Produto())
        if p:
            db.session.add(p)
            db.session.commit()
            flash('Produto cadastrado com sucesso.', 'success')
            return redirect(url_for('admin.produto_detalhe', produto_id=p.id))
    cats = tq(CategoriaProduto).filter_by(ativo=True).order_by(CategoriaProduto.nome).all()
    return render_template('admin/produto_form.html', p=None, categorias=cats)


@admin_bp.route('/produtos/<int:produto_id>', methods=['GET', 'POST'])
@login_required
def produto_detalhe(produto_id):
    p = db.get_or_404(Produto, produto_id)
    if request.method == 'POST':
        if request.form.get('action') == 'excluir':
            if not is_administrador():
                abort(403)
            db.session.delete(p)
            db.session.commit()
            flash('Produto excluído.', 'success')
            return redirect(url_for('admin.produtos'))
        if _build_produto(p):
            db.session.commit()
            flash('Produto atualizado com sucesso.', 'success')
            return redirect(url_for('admin.produto_detalhe', produto_id=p.id))
    cats = tq(CategoriaProduto).filter_by(ativo=True).order_by(CategoriaProduto.nome).all()
    return render_template('admin/produto_form.html', p=p, categorias=cats)


def _build_produto(p):
    nome = request.form.get('nome', '').strip()
    if not nome:
        flash('Nome do produto é obrigatório.', 'error')
        return None

    def _float(field):
        try: return float(_parse_valor_br(request.form.get(field, ''))) or None
        except (ValueError, AttributeError): return None

    def _dec(field, default='0'):
        from decimal import Decimal, InvalidOperation
        raw = _parse_valor_br(request.form.get(field, ''))
        try: return Decimal(raw) if raw else Decimal(default)
        except InvalidOperation: return Decimal(default)

    p.nome            = nome
    p.descricao        = request.form.get('descricao', '').strip() or None
    p.codigo_barras    = request.form.get('codigo_barras', '').strip() or None
    p.preco            = _dec('preco')
    p.preco_custo       = _float('preco_custo')
    p.comissao_valor    = _float('comissao_valor')
    p.comissao_tipo     = request.form.get('comissao_tipo', '%')
    p.unidade_medida    = request.form.get('unidade_medida', 'un')
    p.estoque           = _dec('estoque')
    cat_id = request.form.get('categoria_id', '')
    p.categoria_id      = int(cat_id) if cat_id else None
    p.ativo              = not bool(request.form.get('inativo'))
    p.updated_at         = datetime.utcnow()

    imagem_file = request.files.get('imagem')
    if imagem_file and imagem_file.filename:
        ext = os.path.splitext(secure_filename(imagem_file.filename))[1].lower()
        if ext in _LOGO_EXTS:
            upload_dir = os.path.join(current_app.root_path, 'static', 'uploads', 'produtos')
            os.makedirs(upload_dir, exist_ok=True)
            filename = f"{uuid.uuid4().hex}{ext}"
            imagem_file.save(os.path.join(upload_dir, filename))
            p.imagem_url = f'uploads/produtos/{filename}'
        else:
            flash('Formato de imagem não suportado. Use JPG, PNG, WebP, GIF ou SVG.', 'error')
            return None

    return p


# ── Categorias de produtos ──────────────────────────────────────────────────────

@admin_bp.route('/produtos/categorias', methods=['GET', 'POST'])
@login_required
def produto_categorias():
    if request.method == 'POST':
        action  = request.form.get('action')
        cat_id  = request.form.get('id', '')
        nome    = request.form.get('nome', '').strip()
        descr   = request.form.get('descricao', '').strip() or None

        if action == 'save':
            if not nome:
                flash('Nome é obrigatório.', 'error')
            elif cat_id:
                c = db.get_or_404(CategoriaProduto, int(cat_id))
                c.nome, c.descricao = nome, descr
                db.session.commit()
                flash('Categoria atualizada.', 'success')
            else:
                db.session.add(CategoriaProduto(nome=nome, descricao=descr))
                db.session.commit()
                flash('Categoria criada.', 'success')

        elif action == 'delete' and cat_id:
            if not is_administrador():
                abort(403)
            c = db.get_or_404(CategoriaProduto, int(cat_id))
            if c.produtos:
                flash('Categoria está em uso e não pode ser excluída.', 'error')
            else:
                db.session.delete(c)
                db.session.commit()
                flash('Categoria excluída.', 'success')

        elif action == 'toggle' and cat_id:
            c = db.get_or_404(CategoriaProduto, int(cat_id))
            c.ativo = not c.ativo
            db.session.commit()

        return redirect(url_for('admin.produto_categorias'))

    all_cats = tq(CategoriaProduto).order_by(CategoriaProduto.nome).all()
    return render_template('admin/produto_categorias.html', categorias=all_cats)


# ── Profissionais ─────────────────────────────────────────────────────────────

@admin_bp.route('/profissionais', methods=['GET', 'POST'])
@login_required
def profissionais():
    if request.method == 'POST':
        action  = request.form.get('action')
        prof_id = request.form.get('id', '')

        if action == 'delete' and prof_id:
            if not is_administrador():
                abort(403)
            try:
                p = db.get_or_404(Profissional, int(prof_id))
                n_ag = len(p.agendamentos)
                if n_ag:
                    flash(f'Não é possível excluir: profissional possui {n_ag} agendamento(s). '
                          'Marque-o como inativo em vez de excluir.', 'error')
                else:
                    for com in list(p.comissoes_custom):
                        db.session.delete(com)
                    for bl in list(p.bloqueios):
                        db.session.delete(bl)
                    for c in list(p.comandas):
                        c.profissional_id = None
                    db.session.flush()
                    db.session.delete(p)
                    db.session.commit()
                    flash('Profissional excluído.', 'success')
            except Exception as exc:
                db.session.rollback()
                flash(f'Não foi possível excluir: {exc}', 'error')

        elif action == 'toggle' and prof_id:
            try:
                p = db.get_or_404(Profissional, int(prof_id))
                if not p.ativo and _limite_profissionais_atingido():
                    flash(_msg_limite_profissionais(), 'error')
                else:
                    p.ativo = not p.ativo
                    db.session.commit()
            except Exception as exc:
                db.session.rollback()
                flash(f'Erro: {exc}', 'error')

        return redirect(url_for('admin.profissionais'))

    try:
        all_profs = tq(Profissional).order_by(Profissional.nome).all()
    except Exception as exc:
        flash(f'Erro ao carregar profissionais: {exc}', 'error')
        all_profs = []
    empresa = g.get('empresa')
    return render_template('admin/profissionais.html', profissionais=all_profs,
        limite_atingido=_limite_profissionais_atingido(),
        limite_profissionais=empresa.limite_profissionais if empresa else None)


def _limite_profissionais_atingido(excluir_id=None):
    """True se a empresa já está no (ou acima do) limite de profissionais ativos do plano."""
    empresa = g.get('empresa')
    if not empresa:
        return False
    limite = empresa.limite_profissionais
    if limite is None:
        return False
    q = tq(Profissional).filter_by(ativo=True)
    if excluir_id:
        q = q.filter(Profissional.id != excluir_id)
    return q.count() >= limite


def _msg_limite_profissionais():
    empresa = g.get('empresa')
    limite = empresa.limite_profissionais if empresa else None
    return (f'Seu plano permite no máximo {limite} profissional(is) ativo(s). '
            'Desative outro profissional ou faça upgrade do plano para continuar.')


def _provision_login(p, senha=None):
    """Cria o User de login vinculado a um Profissional. A senha de acesso
    é sempre definida por um administrador — nunca gerada aleatoriamente.
    Se `senha` não for informada, o User é criado sem senha utilizável
    (login bloqueado até um administrador definir uma, via
    profissional_resetar_senha). Retorna (username, senha_texto_puro ou None)."""
    base = re.sub(r'[^a-z0-9]+', '.', p.nome.strip().lower()).strip('.') or 'profissional'
    username = base
    n = 1
    while User.query.filter(db.func.lower(User.username) == username.lower()).first():
        n += 1
        username = f'{base}{n}'
    email = p.email
    if not email or User.query.filter(db.func.lower(User.email) == email.lower()).first():
        email = f'{base}.{uuid.uuid4().hex[:6]}@login.interno'
    u = User(name=p.nome, username=username, email=email, phone=p.telefone,
              role='profissional', profissional_id=p.id, is_active=p.ativo)
    if senha:
        u.set_password(senha)
    db.session.add(u)
    return username, senha


def _save_profissional(p):
    nome = request.form.get('nome', '').strip()
    if not nome:
        flash('Nome é obrigatório.', 'error')
        return False
    desired_ativo = not bool(request.form.get('inativo'))
    if desired_ativo and not p.ativo and _limite_profissionais_atingido(excluir_id=p.id):
        flash(_msg_limite_profissionais(), 'error')
        return False
    telefone = request.form.get('telefone', '').strip()
    if len(telefone) > 20:
        flash('Telefone muito longo (máximo 20 caracteres).', 'error')
        return False
    cat_ids = request.form.getlist('categorias')
    cats    = [db.session.get(Categoria, int(cid)) for cid in cat_ids if cid]
    cats    = [c for c in cats if c]
    p.nome              = nome
    p.cargo             = request.form.get('cargo', '').strip()    or None
    p.email             = request.form.get('email', '').strip()    or None
    p.telefone          = telefone or None
    p.obs               = request.form.get('obs', '').strip()      or None
    p.perfil_acesso     = request.form.get('perfil_acesso', 'profissional')
    p.agendamento_online  = bool(request.form.get('agendamento_online'))
    p.tem_agenda        = bool(request.form.get('tem_agenda'))
    p.ativo             = desired_ativo
    p.categorias        = cats
    uid = request.form.get('unidade_id', '')
    p.unidade_id = int(uid) if uid else None
    eid = request.form.get('expediente_id', '')
    p.expediente_id = int(eid) if eid else None
    if p.user:
        p.user.is_active = p.ativo
        p.user.name = p.nome
        novo_username = request.form.get('username', '').strip()
        if novo_username and novo_username != p.user.username:
            conflito = User.query.filter(db.func.lower(User.username) == novo_username.lower(),
                                          User.id != p.user.id).first()
            if conflito:
                flash(f'Nome de usuário "{novo_username}" já está em uso.', 'error')
            else:
                p.user.username = novo_username
        novo_cpf = request.form.get('cpf', '').strip()
        if novo_cpf != (p.user.cpf or ''):
            conflito_cpf = novo_cpf and User.query.filter(User.cpf == novo_cpf, User.id != p.user.id).first()
            if conflito_cpf:
                flash(f'CPF "{novo_cpf}" já está em uso por outro usuário.', 'error')
            else:
                p.user.cpf = novo_cpf or None

    if request.form.get('remover_foto'):
        p.foto_data = None
        p.foto_mime = None
    foto_file = request.files.get('foto')
    if foto_file and foto_file.filename:
        ext = os.path.splitext(secure_filename(foto_file.filename))[1].lower()
        if ext in _LOGO_EXTS:
            p.foto_data = foto_file.read()
            p.foto_mime = foto_file.mimetype or 'application/octet-stream'
        else:
            flash('Formato de foto não suportado. Use JPG, PNG, WebP, GIF ou SVG.', 'error')

    return True


def _prof_form_ctx():
    return dict(
        cats      = tq(Categoria).filter_by(ativo=True).order_by(Categoria.nome).all(),
        servicos  = tq(Servico).filter_by(ativo=True).order_by(Servico.nome).all(),
        unidades  = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all(),
        expedientes_list = tq(Expediente).order_by(Expediente.nome).all(),
        perfis    = PERFIL_ACESSO,
    )


@admin_bp.route('/profissionais/novo', methods=['GET', 'POST'])
@login_required
def profissional_novo():
    if _limite_profissionais_atingido():
        flash(_msg_limite_profissionais(), 'error')
        return redirect(url_for('admin.profissionais'))
    if request.method == 'POST':
        senha = None
        if is_administrador():
            senha           = request.form.get('senha', '').strip()
            confirmar_senha = request.form.get('confirmar_senha', '').strip()
            if not senha or len(senha) < 6:
                flash('Defina uma senha de acesso com pelo menos 6 caracteres.', 'error')
                senha = False
            elif senha != confirmar_senha:
                flash('As senhas não coincidem.', 'error')
                senha = False

        if senha is not False:
            p = Profissional()
            if _save_profissional(p):
                try:
                    db.session.add(p)
                    db.session.flush()
                    username, senha_criada = _provision_login(p, senha=senha)
                    db.session.commit()
                    if senha_criada:
                        session['_prof_pwd_once'] = {'prof_id': p.id, 'username': username, 'senha': senha_criada}
                    flash('Profissional cadastrado com sucesso.', 'success')
                    return redirect(url_for('admin.profissional_detalhe', prof_id=p.id))
                except Exception as exc:
                    db.session.rollback()
                    flash(f'Erro ao salvar: {exc}', 'error')
    ctx = _prof_form_ctx()
    svcs_data = [{'id': s.id, 'nome': s.nome} for s in ctx['servicos']]
    return render_template('admin/profissional_form.html',
        p=None, categorias=ctx['cats'], perfis=PERFIL_ACESSO,
        unidades=ctx['unidades'], expedientes_list=ctx['expedientes_list'],
        comissoes_data=[], servicos_data=svcs_data)


@admin_bp.route('/profissionais/<int:prof_id>', methods=['GET', 'POST'])
@login_required
def profissional_detalhe(prof_id):
    try:
        p = db.get_or_404(Profissional, prof_id)
    except Exception as exc:
        flash(f'Erro ao carregar profissional: {exc}', 'error')
        return redirect(url_for('admin.profissionais'))
    if request.method == 'POST':
        if _save_profissional(p):
            try:
                db.session.commit()
                flash('Profissional atualizado.', 'success')
                return redirect(url_for('admin.profissional_detalhe', prof_id=p.id))
            except Exception as exc:
                db.session.rollback()
                flash(f'Erro ao salvar: {exc}', 'error')
    try:
        ctx = _prof_form_ctx()
    except Exception as exc:
        flash(f'Erro ao carregar formulário: {exc}', 'error')
        return redirect(url_for('admin.profissionais'))
    comissoes_data = [{
        'id':           c.id,
        'servico_id':   c.servico_id,
        'servico_nome': c.servico.nome if c.servico else '(serviço removido)',
        'valor':        float(c.comissao_valor),
        'tipo':         c.comissao_tipo,
    } for c in p.comissoes_custom]
    svcs_data = [{'id': s.id, 'nome': s.nome} for s in ctx['servicos']]
    credenciais_geradas = None
    pending = session.get('_prof_pwd_once')
    if pending and pending.get('prof_id') == p.id:
        credenciais_geradas = {'username': pending['username'], 'senha': pending['senha']}
        session.pop('_prof_pwd_once', None)
    return render_template('admin/profissional_form.html',
        p=p, categorias=ctx['cats'], perfis=PERFIL_ACESSO,
        unidades=ctx['unidades'], expedientes_list=ctx['expedientes_list'],
        comissoes_data=comissoes_data, servicos_data=svcs_data,
        credenciais_geradas=credenciais_geradas)


@admin_bp.route('/profissionais/<int:prof_id>/resetar-senha', methods=['POST'])
@login_required
def profissional_resetar_senha(prof_id):
    if not is_administrador():
        abort(403)
    p = db.get_or_404(Profissional, prof_id)
    senha = request.form.get('senha', '').strip()
    if not senha or len(senha) < 6:
        flash('Defina uma senha de acesso com pelo menos 6 caracteres.', 'error')
        return redirect(url_for('admin.profissional_detalhe', prof_id=p.id))
    try:
        if p.user:
            p.user.set_password(senha)
            username = p.user.username
        else:
            username, senha = _provision_login(p, senha=senha)
        db.session.commit()
        session['_prof_pwd_once'] = {'prof_id': p.id, 'username': username, 'senha': senha}
        flash('Senha definida com sucesso.', 'success')
    except Exception as exc:
        db.session.rollback()
        flash(f'Erro ao definir senha: {exc}', 'error')
    return redirect(url_for('admin.profissional_detalhe', prof_id=p.id))


@admin_bp.route('/profissionais/<int:prof_id>/comissao', methods=['POST'])
@login_required
def profissional_comissao_add(prof_id):
    db.get_or_404(Profissional, prof_id)
    data   = request.get_json(silent=True) or {}
    svc_id = data.get('servico_id')
    valor  = data.get('comissao_valor')
    tipo   = data.get('comissao_tipo', '%')
    if not svc_id or valor is None:
        return jsonify({'ok': False, 'error': 'Dados incompletos.'}), 400
    if ComissaoProfissional.query.filter_by(
            profissional_id=prof_id, servico_id=int(svc_id)).first():
        return jsonify({'ok': False, 'error': 'Comissão já cadastrada para este serviço.'}), 400
    svc = db.session.get(Servico, int(svc_id))
    if not svc:
        return jsonify({'ok': False, 'error': 'Serviço não encontrado.'}), 404
    try:
        valor_f = float(_parse_valor_br(str(valor)))
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Valor inválido.'}), 400
    c = ComissaoProfissional(
        profissional_id=prof_id,
        servico_id=int(svc_id),
        comissao_valor=valor_f,
        comissao_tipo='%' if tipo not in ('%', 'R') else tipo,
    )
    db.session.add(c)
    db.session.commit()
    return jsonify({
        'ok': True, 'id': c.id,
        'servico_id': c.servico_id, 'servico_nome': svc.nome,
        'valor': float(c.comissao_valor), 'tipo': c.comissao_tipo,
    })


@admin_bp.route('/profissionais/<int:prof_id>/comissao/<int:com_id>/delete', methods=['POST'])
@login_required
def profissional_comissao_delete(prof_id, com_id):
    c = ComissaoProfissional.query.filter_by(id=com_id, profissional_id=prof_id).first_or_404()
    db.session.delete(c)
    db.session.commit()
    return jsonify({'ok': True})


# ── Escalas por unidade ────────────────────────────────────────────────────────

@admin_bp.route('/profissionais/<int:prof_id>/escala-data', methods=['GET'])
@login_required
def profissional_escala_data(prof_id):
    """Retorna a escala ativa do profissional em uma data específica (query param ?data=YYYY-MM-DD)."""
    db.get_or_404(Profissional, prof_id)
    from datetime import date as _date
    data_str = request.args.get('data', '')
    try:
        data = _date.fromisoformat(data_str)
    except ValueError:
        return jsonify({'escala': None})
    escala = EscalaProfissionalUnidade.query.filter(
        EscalaProfissionalUnidade.profissional_id == prof_id,
        EscalaProfissionalUnidade.data_inicio <= data,
        EscalaProfissionalUnidade.data_fim    >= data,
    ).first()
    if not escala:
        return jsonify({'escala': None})
    return jsonify({'escala': {
        'unidade_id':   escala.unidade_id,
        'unidade_nome': escala.unidade.label(),
        'data_inicio':  escala.data_inicio.strftime('%d/%m/%Y'),
        'data_fim':     escala.data_fim.strftime('%d/%m/%Y'),
    }})


@admin_bp.route('/profissionais/<int:prof_id>/escalas', methods=['GET'])
@login_required
def profissional_escalas(prof_id):
    db.get_or_404(Profissional, prof_id)
    escalas = EscalaProfissionalUnidade.query.filter_by(
        profissional_id=prof_id
    ).order_by(EscalaProfissionalUnidade.data_inicio).all()
    return jsonify([{
        'id':          e.id,
        'unidade_id':  e.unidade_id,
        'unidade_nome': e.unidade.label(),
        'data_inicio': e.data_inicio.isoformat(),
        'data_fim':    e.data_fim.isoformat(),
    } for e in escalas])


@admin_bp.route('/profissionais/<int:prof_id>/escalas', methods=['POST'])
@login_required
def profissional_escala_add(prof_id):
    db.get_or_404(Profissional, prof_id)
    data       = request.get_json(silent=True) or {}
    unidade_id = data.get('unidade_id')
    di_str     = data.get('data_inicio', '').strip()
    df_str     = data.get('data_fim', '').strip()
    if not unidade_id or not di_str or not df_str:
        return jsonify({'ok': False, 'error': 'Dados incompletos.'}), 400
    unidade = db.session.get(Unidade, int(unidade_id))
    if not unidade:
        return jsonify({'ok': False, 'error': 'Unidade não encontrada.'}), 404
    from datetime import date as _date
    try:
        di = _date.fromisoformat(di_str)
        df = _date.fromisoformat(df_str)
    except ValueError:
        return jsonify({'ok': False, 'error': 'Datas inválidas.'}), 400
    if df < di:
        return jsonify({'ok': False, 'error': 'Data fim deve ser igual ou posterior à data início.'}), 400
    e = EscalaProfissionalUnidade(
        profissional_id=prof_id,
        unidade_id=int(unidade_id),
        data_inicio=di,
        data_fim=df,
    )
    db.session.add(e)
    db.session.commit()
    return jsonify({
        'ok': True, 'id': e.id,
        'unidade_id': e.unidade_id, 'unidade_nome': unidade.label(),
        'data_inicio': e.data_inicio.isoformat(), 'data_fim': e.data_fim.isoformat(),
    })


@admin_bp.route('/profissionais/<int:prof_id>/escalas/<int:escala_id>/delete', methods=['POST'])
@login_required
def profissional_escala_delete(prof_id, escala_id):
    e = EscalaProfissionalUnidade.query.filter_by(
        id=escala_id, profissional_id=prof_id
    ).first_or_404()
    db.session.delete(e)
    db.session.commit()
    return jsonify({'ok': True})


# ── Unidades ──────────────────────────────────────────────────────────────────

@admin_bp.route('/unidades', methods=['GET', 'POST'])
@login_required
def unidades():
    if request.method == 'POST':
        action = request.form.get('action')
        uid    = request.form.get('id', '')

        if action == 'save':
            nome      = request.form.get('nome', '').strip()
            cidade    = request.form.get('cidade', '').strip() or None
            estado    = request.form.get('estado', '').strip() or None
            telefone  = request.form.get('telefone', '').strip() or None
            street_view_url = request.form.get('street_view_url', '').strip() or None
            if not nome:
                flash('Nome da unidade é obrigatório.', 'error')
            else:
                u = db.get_or_404(Unidade, int(uid)) if uid else Unidade()
                if not uid:
                    db.session.add(u)
                u.nome     = nome
                u.cidade   = cidade
                u.estado   = estado
                u.telefone = telefone
                u.street_view_url = street_view_url
                db.session.commit()
                flash('Unidade salva com sucesso.', 'success')

        elif action == 'toggle' and uid:
            u = db.get_or_404(Unidade, int(uid))
            u.ativo = not u.ativo
            db.session.commit()

        elif action == 'delete' and uid:
            if not is_administrador():
                abort(403)
            u = db.get_or_404(Unidade, int(uid))
            if (u.profissionais or u.agendamentos or u.escalas or u.comandas
                    or u.contas_pagar or u.contas_receber):
                flash('Unidade está em uso e não pode ser excluída.', 'error')
            else:
                db.session.delete(u)
                db.session.commit()
                flash('Unidade excluída.', 'success')

        return redirect(url_for('admin.unidades'))

    todas_unidades = tq(Unidade).order_by(Unidade.nome).all()
    return render_template('admin/unidades.html', unidades=todas_unidades)


# ── Expedientes ───────────────────────────────────────────────────────────────

def _save_expediente_dias(e):
    from datetime import time as _time
    from models import ExpedienteDia
    e.dias.clear()
    db.session.flush()  # garante DELETE antes dos INSERTs (evita violação de uq_expdia)
    for dia in range(7):
        if not request.form.get(f'dia_{dia}_ativo'):
            continue
        hi = request.form.get(f'dia_{dia}_hi', '').strip()
        hf = request.form.get(f'dia_{dia}_hf', '').strip()
        if not hi or not hf:
            continue
        try:
            hi_t = _time(*map(int, hi.split(':')))
            hf_t = _time(*map(int, hf.split(':')))
        except Exception:
            continue
        almoco_ativo = request.form.get(f'dia_{dia}_almoco')
        ai_t = af_t = None
        if almoco_ativo:
            ai = request.form.get(f'dia_{dia}_ai', '').strip()
            af = request.form.get(f'dia_{dia}_af', '').strip()
            try:
                ai_t = _time(*map(int, ai.split(':'))) if ai else None
                af_t = _time(*map(int, af.split(':'))) if af else None
            except Exception:
                pass
        e.dias.append(ExpedienteDia(
            dia_semana=dia, hora_inicio=hi_t, hora_fim=hf_t,
            almoco_inicio=ai_t, almoco_fim=af_t,
        ))


@admin_bp.route('/expedientes')
@login_required
def expedientes():
    from models import DIAS_SEMANA_ABREV
    all_exps = tq(Expediente).order_by(Expediente.nome).all()
    return render_template('admin/expedientes.html',
        expedientes=all_exps, dias_abrev=DIAS_SEMANA_ABREV)


@admin_bp.route('/expedientes/novo', methods=['GET', 'POST'])
@login_required
def expediente_novo():
    if request.method == 'POST':
        try:
            nome = request.form.get('nome', '').strip() or 'Expediente'
            e = Expediente(nome=nome)
            db.session.add(e)
            db.session.flush()
            _save_expediente_dias(e)
            db.session.commit()
            flash('Expediente criado com sucesso.', 'success')
            return redirect(url_for('admin.expedientes'))
        except Exception as exc:
            db.session.rollback()
            flash(f'Erro ao criar expediente: {exc}', 'error')
    return render_template('admin/expediente_form.html', e=None, dias=DIAS_SEMANA, dias_map={})


@admin_bp.route('/expedientes/<int:exp_id>', methods=['GET', 'POST'])
@login_required
def expediente_detalhe(exp_id):
    from models import DIAS_SEMANA_ABREV
    try:
        e = db.get_or_404(Expediente, exp_id)
    except Exception as exc:
        flash(f'Erro ao carregar expediente: {exc}', 'error')
        return redirect(url_for('admin.expedientes'))
    if request.method == 'POST':
        try:
            nome = request.form.get('nome', '').strip()
            if nome:
                e.nome = nome
            _save_expediente_dias(e)
            db.session.commit()
            flash('Expediente atualizado.', 'success')
            return redirect(url_for('admin.expedientes'))
        except Exception as exc:
            db.session.rollback()
            flash(f'Erro ao salvar expediente: {exc}', 'error')
    try:
        dias_map = {d.dia_semana: d for d in e.dias}
    except Exception as exc:
        flash(f'Erro ao carregar dias do expediente: {exc}', 'error')
        dias_map = {}
    return render_template('admin/expediente_form.html',
        e=e, dias=DIAS_SEMANA, dias_map=dias_map, dias_abrev=DIAS_SEMANA_ABREV)


@admin_bp.route('/expedientes/<int:exp_id>/excluir', methods=['POST'])
@login_required
def expediente_excluir(exp_id):
    try:
        e = db.get_or_404(Expediente, exp_id)
        for p in e.profissionais_vinculados:
            p.expediente_id = None
        db.session.delete(e)
        db.session.commit()
        flash('Expediente excluído.', 'success')
    except Exception as exc:
        db.session.rollback()
        flash(f'Erro ao excluir expediente: {exc}', 'error')
    return redirect(url_for('admin.expedientes'))


# ── Bloqueios de Agenda ───────────────────────────────────────────────────────

def _parse_hora_bloqueio(valor):
    from datetime import time as _time
    h, m = map(int, valor.split(':'))
    return _time(h, m)


def _validar_bloqueio_base(b):
    """Preenche profissional/data/dia_inteiro/motivo a partir do form. Não
    toca em hora_inicio/hora_fim — isso fica a cargo de cada caminho (edição
    de um único bloqueio vs. criação com múltiplas janelas de horário).

    Modo 'recorrente' (recorrente_diario=1): não pede data_inicio/data_fim do
    usuário — o bloqueio vale a partir de hoje, indefinidamente. Como o
    modelo não tem data_fim opcional, usamos um horizonte bem distante
    (10 anos) como 'sem término' pra reaproveitar a mesma checagem de
    conflito (_find_bloqueio_conflict), que já trata o período como
    recorrência diária do horário. Exige pelo menos um dia da semana
    marcado (dias_semana[]) — "Selecionar todos os dias" no form marca os 7,
    reproduzindo o comportamento antigo de bloqueio diário indiscriminado."""
    from datetime import date, timedelta
    prof_id            = request.form.get('profissional_id', '').strip()
    dia_inteiro        = bool(request.form.get('dia_inteiro'))
    recorrente_diario  = bool(request.form.get('recorrente_diario'))
    motivo             = request.form.get('motivo', '').strip() or None

    b.profissional_id   = int(prof_id) if prof_id else None
    b.dia_inteiro        = dia_inteiro
    b.recorrente_diario  = recorrente_diario
    b.motivo             = motivo

    if recorrente_diario:
        dias_raw = request.form.getlist('dias_semana[]')
        dias_validos = sorted({int(d) for d in dias_raw if d.strip().isdigit() and 0 <= int(d) <= 6})
        if not dias_validos:
            flash('Selecione ao menos um dia da semana pro bloqueio recorrente.', 'error')
            return False
        b.dias_semana = ','.join(str(d) for d in dias_validos)
        b.data_inicio = date.today()
        b.data_fim    = date.today() + timedelta(days=3650)
        return True

    b.dias_semana = None
    data_ini = request.form.get('data_inicio', '').strip()
    data_fim = request.form.get('data_fim', '').strip()
    if not data_ini or not data_fim:
        flash('Data de início e fim são obrigatórias.', 'error')
        return False

    try:
        b.data_inicio = date.fromisoformat(data_ini)
        b.data_fim    = date.fromisoformat(data_fim)
    except ValueError:
        flash('Data inválida.', 'error')
        return False

    if b.data_fim < b.data_inicio:
        flash('Data fim não pode ser anterior à data início.', 'error')
        return False

    return True


def _parse_dias_semana(dias_semana_str):
    """None = vale todo santo dia (bloqueio sem recorte por dia da semana,
    inclusive bloqueios antigos criados antes da coluna dias_semana
    existir); caso contrário, o conjunto de dias (0=domingo..6=sábado, ver
    DIAS_SEMANA em models.py) em que o bloqueio vale."""
    if not dias_semana_str:
        return None
    return {int(d) for d in dias_semana_str.split(',') if d.strip().isdigit()}


def _dias_semana_podem_coincidir(a, b):
    """True se os dois conjuntos de dias da semana (ver _parse_dias_semana)
    têm algum dia em comum — None sempre coincide, por valer todo dia."""
    if a is None or b is None:
        return True
    return bool(a & b)


def _find_bloqueio_sobreposto(profissional_id, data_inicio, data_fim, dia_inteiro, hora_inicio, hora_fim,
                               dias_semana=None, exclude_id=None):
    """Retorna o primeiro BloqueioAgenda já existente que se sobrepõe ao que
    está sendo criado/editado (mesmos dias e horários) — ou None. Mesma
    convenção de escopo de _find_bloqueio_conflict: um bloqueio geral
    (profissional_id None) vale pra qualquer profissional, então sobrepõe
    tanto outro bloqueio geral quanto um de profissional específico, e
    vice-versa; dois bloqueios de profissionais diferentes nunca conflitam
    entre si. Dois bloqueios recorrentes em dias da semana diferentes (ex:
    Segunda/Quarta vs Terça/Quinta) também não conflitam, mesmo com
    período e horário iguais — nunca caem no mesmo dia do calendário."""
    q = tq(BloqueioAgenda).filter(
        BloqueioAgenda.data_inicio <= data_fim,
        BloqueioAgenda.data_fim    >= data_inicio,
    )
    if profissional_id is not None:
        q = q.filter(db.or_(
            BloqueioAgenda.profissional_id == profissional_id,
            BloqueioAgenda.profissional_id.is_(None),
        ))
    if exclude_id is not None:
        q = q.filter(BloqueioAgenda.id != exclude_id)
    novos_dias = _parse_dias_semana(dias_semana)
    for existing in q.all():
        if not _dias_semana_podem_coincidir(novos_dias, _parse_dias_semana(existing.dias_semana)):
            continue
        if dia_inteiro or existing.dia_inteiro:
            return existing
        if existing.hora_inicio is None or existing.hora_fim is None:
            continue
        if hora_inicio < existing.hora_fim and hora_fim > existing.hora_inicio:
            return existing
    return None


def _build_bloqueio(b):
    """Cria/edita um único bloqueio — usado na edição, que sempre lida com
    uma única janela de horário (a criação aceita múltiplas, ver
    agenda_bloqueios())."""
    if not _validar_bloqueio_base(b):
        return False

    if b.dia_inteiro:
        b.hora_inicio = None
        b.hora_fim    = None
        return True

    horas_ini = request.form.getlist('hora_inicio[]')
    horas_fim = request.form.getlist('hora_fim[]')
    hi = (horas_ini[0] if horas_ini else '').strip()
    hf = (horas_fim[0] if horas_fim else '').strip()
    if not hi or not hf:
        flash('Informe hora início e fim.', 'error')
        return False
    try:
        b.hora_inicio = _parse_hora_bloqueio(hi)
        b.hora_fim    = _parse_hora_bloqueio(hf)
    except Exception:
        flash('Hora inválida.', 'error')
        return False

    return True


@admin_bp.route('/agenda/bloqueios', methods=['GET', 'POST'])
@login_required
def agenda_bloqueios():
    from datetime import date, timedelta
    if not bloqueios_pode_gerenciar():
        abort(403)
    own_mode = agenda_scope() != 'all'
    prof_logado = current_profissional() if own_mode else None

    if request.method == 'POST':
        action = request.form.get('action', '')

        if action == 'bulk_delete':
            ids = [int(i) for i in request.form.getlist('ids') if i.isdigit()]
            n = 0
            if ids:
                q_del = tq(BloqueioAgenda).filter(BloqueioAgenda.id.in_(ids))
                if own_mode:
                    q_del = q_del.filter(BloqueioAgenda.profissional_id == (prof_logado.id if prof_logado else -1))
                n = q_del.delete(synchronize_session=False)
                db.session.commit()
            if n:
                flash(f'{n} bloqueio(s) removido(s).', 'success')
            return redirect(url_for('admin.agenda_bloqueios'))

        base = BloqueioAgenda()
        if not _validar_bloqueio_base(base):
            return redirect(url_for('admin.agenda_bloqueios'))
        if own_mode:
            # Perfil Profissional só cria bloqueio para si mesmo — nunca
            # geral (sem profissional) nem para outro profissional.
            if not prof_logado:
                abort(403)
            base.profissional_id = prof_logado.id

        if base.dia_inteiro:
            sobreposto = _find_bloqueio_sobreposto(base.profissional_id, base.data_inicio, base.data_fim,
                                                    True, None, None, dias_semana=base.dias_semana)
            if sobreposto:
                flash('Já existe um bloqueio sobreposto a esses dias/horário '
                      f'({sobreposto.motivo or "sem motivo informado"}).', 'error')
                return redirect(url_for('admin.agenda_bloqueios'))
            db.session.add(base)
            db.session.commit()
            flash('Bloqueio criado com sucesso.', 'success')
            return redirect(url_for('admin.agenda_bloqueios'))

        horas_ini = request.form.getlist('hora_inicio[]')
        horas_fim = request.form.getlist('hora_fim[]')
        pares = [(hi.strip(), hf.strip()) for hi, hf in zip(horas_ini, horas_fim)
                 if hi.strip() and hf.strip()]
        if not pares:
            flash('Informe pelo menos um horário de início e fim.', 'error')
            return redirect(url_for('admin.agenda_bloqueios'))

        criados = 0
        janelas_desta_requisicao = []  # (hora_ini, hora_fim) já aceitas aqui — pares ainda não commitados não aparecem na query de _find_bloqueio_sobreposto
        for hi, hf in pares:
            try:
                hora_ini_t = _parse_hora_bloqueio(hi)
                hora_fim_t = _parse_hora_bloqueio(hf)
            except Exception:
                flash(f'Horário inválido: {hi} - {hf}.', 'error')
                continue
            if hora_fim_t <= hora_ini_t:
                flash(f'Hora fim deve ser depois da hora início ({hi} - {hf}).', 'error')
                continue
            if any(hora_ini_t < jf and hora_fim_t > ji for ji, jf in janelas_desta_requisicao):
                flash(f'Os horários informados se sobrepõem entre si ({hi} - {hf}).', 'error')
                continue
            sobreposto = _find_bloqueio_sobreposto(base.profissional_id, base.data_inicio, base.data_fim,
                                                    False, hora_ini_t, hora_fim_t, dias_semana=base.dias_semana)
            if sobreposto:
                flash(f'Horário {hi} - {hf} já está bloqueado '
                      f'({sobreposto.motivo or "sem motivo informado"}).', 'error')
                continue
            db.session.add(BloqueioAgenda(
                profissional_id=base.profissional_id,
                data_inicio=base.data_inicio,
                data_fim=base.data_fim,
                dia_inteiro=False,
                recorrente_diario=base.recorrente_diario,
                dias_semana=base.dias_semana,
                motivo=base.motivo,
                hora_inicio=hora_ini_t,
                hora_fim=hora_fim_t,
            ))
            janelas_desta_requisicao.append((hora_ini_t, hora_fim_t))
            criados += 1

        if criados:
            db.session.commit()
            if criados == 1:
                flash('Bloqueio criado com sucesso.', 'success')
            else:
                flash(f'{criados} bloqueios criados com sucesso (um para cada horário informado).', 'success')
        return redirect(url_for('admin.agenda_bloqueios'))

    # Filtros
    resp_q  = request.args.get('responsavel', '').strip()
    dt_ini  = request.args.get('dt_ini', '')
    dt_fim  = request.args.get('dt_fim', '')

    q = tq(BloqueioAgenda)
    if own_mode:
        q = q.filter(BloqueioAgenda.profissional_id == (prof_logado.id if prof_logado else -1))
    elif resp_q:
        q = q.join(BloqueioAgenda.profissional).filter(
            Profissional.nome.ilike(f'%{resp_q}%')
        )
    if dt_ini:
        try:
            q = q.filter(BloqueioAgenda.data_fim >= date.fromisoformat(dt_ini))
        except ValueError:
            pass
    if dt_fim:
        try:
            q = q.filter(BloqueioAgenda.data_inicio <= date.fromisoformat(dt_fim))
        except ValueError:
            pass

    bloqueios = q.order_by(BloqueioAgenda.data_inicio.desc(), BloqueioAgenda.hora_inicio).all()
    profissionais = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()

    hoje  = date.today()
    d_ini = dt_ini or hoje.isoformat()
    d_fim = dt_fim or (hoje + timedelta(days=365)).isoformat()

    return render_template('admin/agenda_bloqueios.html',
        bloqueios=bloqueios, profissionais=profissionais,
        resp_q=resp_q, dt_ini=d_ini, dt_fim=d_fim,
        own_mode=own_mode, prof_logado=prof_logado,
        dias_semana_opcoes=DIAS_SEMANA, dias_semana_abrev=DIAS_SEMANA_ABREV)


@admin_bp.route('/agenda/bloqueios/<int:bl_id>/editar', methods=['POST'])
@login_required
def agenda_bloqueio_editar(bl_id):
    b = db.get_or_404(BloqueioAgenda, bl_id)
    if not bloqueios_pode_gerenciar(b):
        abort(403)
    if _build_bloqueio(b):
        if agenda_scope() != 'all':
            # Perfil Profissional não pode reatribuir o bloqueio a outro
            # profissional — força de volta para si mesmo.
            prof = current_profissional()
            b.profissional_id = prof.id if prof else None
        sobreposto = _find_bloqueio_sobreposto(b.profissional_id, b.data_inicio, b.data_fim,
                                                b.dia_inteiro, b.hora_inicio, b.hora_fim,
                                                dias_semana=b.dias_semana, exclude_id=b.id)
        if sobreposto:
            db.session.rollback()
            flash('Já existe um bloqueio sobreposto a esses dias/horário '
                  f'({sobreposto.motivo or "sem motivo informado"}).', 'error')
            return redirect(url_for('admin.agenda_bloqueios'))
        db.session.commit()
        flash('Bloqueio atualizado.', 'success')
    return redirect(url_for('admin.agenda_bloqueios'))


@admin_bp.route('/agenda/bloqueios/<int:bl_id>/excluir', methods=['POST'])
@login_required
def agenda_bloqueio_excluir(bl_id):
    b = db.get_or_404(BloqueioAgenda, bl_id)
    if not bloqueios_pode_gerenciar(b):
        abort(403)
    db.session.delete(b)
    db.session.commit()
    flash('Bloqueio removido.', 'success')
    return redirect(url_for('admin.agenda_bloqueios'))


# ── Agenda — Listagem ────────────────────────────────────────────────────────

@admin_bp.route('/agenda/listagem', methods=['GET', 'POST'])
@login_required
def agenda_listagem():
    from datetime import date, timedelta

    if request.method == 'POST':
        # Qualquer perfil autenticado pode excluir qualquer agendamento
        # listado aqui — ver AgendamentoHistorico (uma linha por agendamento
        # excluído, pra manter o registro de quem fez a exclusão em massa).
        ids = request.form.getlist('ids')
        if ids:
            alvo = tq(Agendamento).filter(Agendamento.id.in_(
                [int(i) for i in ids if i.isdigit()]
            )).all()
            for a in alvo:
                _registrar_historico_agendamento(a.id, a.nome_cliente, a.data, 'excluido', _descricao_snapshot(a))
                db.session.delete(a)
            n_del = len(alvo)
            db.session.commit()
            flash(f'{n_del} agendamento(s) removido(s).', 'success')
        return redirect(url_for('admin.agenda_listagem',
                                responsavel=request.form.get('responsavel',''),
                                dt_ini=request.form.get('dt_ini',''),
                                dt_fim=request.form.get('dt_fim','')))

    resp_q = request.args.get('responsavel', '').strip()
    dt_ini = request.args.get('dt_ini', '')
    dt_fim = request.args.get('dt_fim', '')

    # Visualização liberada pra qualquer perfil ver a listagem de qualquer
    # profissional — só excluir (abaixo, no POST) continua restrito.
    q = tq(Agendamento).join(Agendamento.profissional)

    if resp_q:
        q = q.filter(Profissional.nome.ilike(f'%{resp_q}%'))
    if dt_ini:
        try:
            q = q.filter(Agendamento.data >= date.fromisoformat(dt_ini))
        except ValueError:
            pass
    if dt_fim:
        try:
            q = q.filter(Agendamento.data <= date.fromisoformat(dt_fim))
        except ValueError:
            pass

    agendamentos = q.order_by(Agendamento.data.desc(), Agendamento.hora_inicio).all()
    profissionais = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()
    servicos      = tq(Servico).filter_by(ativo=True).order_by(Servico.nome).all()

    hoje  = date.today()
    d_ini = dt_ini or hoje.isoformat()
    d_fim = dt_fim or (hoje + timedelta(days=365)).isoformat()

    return render_template('admin/agenda_listagem.html',
        agendamentos=agendamentos, profissionais=profissionais, servicos=servicos,
        resp_q=resp_q, dt_ini=d_ini, dt_fim=d_fim)


# ── Agenda ───────────────────────────────────────────────────────────────────

def _aplicar_ordem_colunas_agenda(profissionais, ordem_json):
    """Reordena as colunas de profissionais da agenda conforme a preferência
    salva pelo usuário (lista de ids em JSON). Profissionais que não estão
    mais na lista salva (novo cadastro, por exemplo) entram no final, na
    ordem alfabética padrão."""
    if not ordem_json:
        return profissionais
    try:
        ordem = json.loads(ordem_json)
    except (ValueError, TypeError):
        return profissionais
    if not isinstance(ordem, list):
        return profissionais
    por_id = {p.id: p for p in profissionais}
    ordenados = [por_id[i] for i in ordem if i in por_id]
    restantes = [p for p in profissionais if p.id not in set(ordem)]
    return ordenados + restantes


def _ler_filtro_mobile():
    """Lê o filtro da agenda mobile salvo pelo usuário logado (ver
    User.agenda_filtro_mobile). Sem preferência salva ainda, cai no padrão:
    visão diária, todos os profissionais, nenhum "último selecionado"."""
    default = {'tipo': 'dia', 'profissional_ids': [], 'profissional_atual_id': None}
    bruto = current_user.agenda_filtro_mobile
    if not bruto:
        return default
    try:
        dado = json.loads(bruto)
    except (ValueError, TypeError):
        return default
    if not isinstance(dado, dict):
        return default
    tipo = dado.get('tipo')
    if tipo not in ('dia', 'semana', 'grade', 'listagem'):
        tipo = 'dia'
    ids = dado.get('profissional_ids')
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        ids = []
    atual_id = dado.get('profissional_atual_id')
    if not isinstance(atual_id, int):
        atual_id = None
    return {'tipo': tipo, 'profissional_ids': ids, 'profissional_atual_id': atual_id}


@admin_bp.route('/agenda')
@login_required
def agenda():
    from datetime import date
    data_str = request.args.get('data', date.today().isoformat())
    try:
        data_sel = date.fromisoformat(data_str)
    except ValueError:
        data_sel = date.today()
    profissionais_ativos = tq(Profissional).filter_by(ativo=True, tem_agenda=True).order_by(Profissional.nome).all()
    profissionais_ativos = _aplicar_ordem_colunas_agenda(
        profissionais_ativos, current_user.agenda_ordem_profissionais)
    servicos_ativos      = tq(Servico).filter_by(ativo=True).order_by(Servico.nome).all()
    unidades_ativas      = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()
    profs_json = [{
        'id': p.id, 'nome': p.nome,
        'cor': p.avatar_cor(), 'iniciais': p.avatar_iniciais(),
        'foto_url': url_for('profissional_foto_serve', prof_id=p.id) if p.foto_data else None,
    } for p in profissionais_ativos]
    filtro_mobile = _ler_filtro_mobile()
    # ?tipo= permite trocar de visão vindo de outra tela (ex: os links da
    # Listagem pra voltar direto pra Dia/Semana/Grade) sem passar pelas
    # abas dentro da própria agenda — e já fica salvo pra próxima vez.
    tipo_param = request.args.get('tipo')
    if tipo_param in ('dia', 'semana', 'grade', 'listagem') and tipo_param != filtro_mobile['tipo']:
        filtro_mobile['tipo'] = tipo_param
        current_user.agenda_filtro_mobile = json.dumps(filtro_mobile)
        db.session.commit()
    return render_template('admin/agenda.html',
        data_sel=data_sel,
        profissionais=profissionais_ativos,
        profissionais_json=profs_json,
        servicos=servicos_ativos,
        unidades=unidades_ativas,
        formas=FORMA_PAGAMENTO,
        filtro_mobile=filtro_mobile,
        usuario_profissional_id=current_user.profissional_id,
    )


@admin_bp.route('/agenda/ordem-colunas', methods=['POST'])
@login_required
def agenda_ordem_colunas():
    """Salva a ordem de colunas de profissionais escolhida pelo usuário
    logado (drag-and-drop na agenda). É por usuário, não por empresa."""
    body = request.get_json(silent=True) or {}
    ordem = body.get('ordem')
    if not isinstance(ordem, list) or not all(isinstance(i, int) for i in ordem):
        return jsonify({'ok': False, 'error': 'Formato inválido.'}), 400
    ids_validos = {p.id for p in tq(Profissional).filter(Profissional.id.in_(ordem)).all()}
    ordem_filtrada = [i for i in ordem if i in ids_validos]
    current_user.agenda_ordem_profissionais = json.dumps(ordem_filtrada)
    db.session.commit()
    return jsonify({'ok': True})


@admin_bp.route('/agenda/filtro-mobile', methods=['POST'])
@login_required
def agenda_filtro_mobile_salvar():
    """Salva o filtro da agenda no mobile (tipo de visão + profissionais
    escolhidos) pro usuário logado, pra vir aplicado automaticamente da
    próxima vez que ele abrir a Agenda — mesmo padrão de
    agenda_ordem_colunas, mas aqui é específico da visão mobile."""
    body = request.get_json(silent=True) or {}
    tipo = body.get('tipo')
    if tipo not in ('dia', 'semana', 'grade', 'listagem'):
        tipo = 'dia'
    ids_brutos = body.get('profissional_ids')
    if not isinstance(ids_brutos, list):
        ids_brutos = []
    try:
        ids = [int(i) for i in ids_brutos]
    except (TypeError, ValueError):
        ids = []
    ids_validos = {p.id for p in tq(Profissional).filter(Profissional.id.in_(ids)).all()} if ids else set()
    ids_filtrados = [i for i in ids if i in ids_validos]

    atual_id = None
    atual_bruto = body.get('profissional_atual_id')
    if atual_bruto is not None:
        try:
            candidato = int(atual_bruto)
        except (TypeError, ValueError):
            candidato = None
        if candidato is not None and tq(Profissional).filter_by(id=candidato).first():
            atual_id = candidato

    current_user.agenda_filtro_mobile = json.dumps({
        'tipo': tipo, 'profissional_ids': ids_filtrados, 'profissional_atual_id': atual_id,
    })
    db.session.commit()
    return jsonify({'ok': True})


def _build_expedientes_para_data(data_sel):
    """Retorna lista de blocos de indisponibilidade para cada profissional com expediente."""
    dow = data_sel.isoweekday() % 7  # 0=dom..6=sáb
    profs = tq(Profissional).filter(
        Profissional.ativo == True,
        Profissional.tem_agenda == True,
        Profissional.expediente_id.isnot(None),
    ).all()
    result = []
    for prof in profs:
        dia = ExpedienteDia.query.filter_by(
            expediente_id=prof.expediente_id, dia_semana=dow
        ).first()
        if dia:
            result.append({
                'profissional_id': prof.id,
                'hora_inicio':  dia.hora_inicio.strftime('%H:%M'),
                'hora_fim':     dia.hora_fim.strftime('%H:%M'),
                'almoco_inicio': dia.almoco_inicio.strftime('%H:%M') if dia.almoco_inicio else None,
                'almoco_fim':    dia.almoco_fim.strftime('%H:%M')    if dia.almoco_fim    else None,
                'dia_todo': False,
            })
        else:
            # Tem expediente mas não trabalha neste dia
            result.append({'profissional_id': prof.id, 'dia_todo': True,
                           'hora_inicio': None, 'hora_fim': None,
                           'almoco_inicio': None, 'almoco_fim': None})
    return result


@admin_bp.route('/agenda/dados')
@login_required
def agenda_dados():
    from datetime import date
    data_str = request.args.get('data', date.today().isoformat())
    try:
        data_sel = date.fromisoformat(data_str)
    except ValueError:
        data_sel = date.today()
    # data_fim é opcional — usado pela visão semanal do mobile pra trazer a
    # semana inteira numa só chamada. Sem ela, comportamento 100% igual ao
    # de antes (só o dia de data_sel), é o que a grade do desktop usa.
    data_fim_str = request.args.get('data_fim', '')
    try:
        data_fim = date.fromisoformat(data_fim_str) if data_fim_str else data_sel
    except ValueError:
        data_fim = data_sel
    if data_fim < data_sel:
        data_fim = data_sel

    # Visualização e edição da agenda são liberadas pra qualquer perfil, em
    # qualquer profissional (web e mobile usam este mesmo endpoint) — ver
    # AgendamentoHistorico (agenda_novo/agenda_editar/agenda_excluir/
    # agenda_status) pra quem precisa identificar quem alterou o quê.
    ags_q = tq(Agendamento).filter(Agendamento.data >= data_sel, Agendamento.data <= data_fim)
    ags = ags_q.order_by(Agendamento.data, Agendamento.hora_inicio).all()
    bls = tq(BloqueioAgenda).filter(
        BloqueioAgenda.data_inicio <= data_fim,
        BloqueioAgenda.data_fim    >= data_sel,
    ).all()
    return jsonify({
        'events': [{
            'id':              a.id,
            'data':            a.data.isoformat(),
            'nome_cliente':    a.nome_cliente,
            'cliente_id':      a.cliente_id,
            'telefone':        a.telefone or '',
            'profissional_id': a.profissional_id,
            'servico_id':      a.servico_id,
            'servico_nome':    (', '.join(i.descricao for i in a.comanda.itens)
                               if a.comanda and a.comanda.itens
                               else ', '.join(s.nome for s in a.servicos_lista)
                               if a.servicos_lista
                               else (a.servico.nome if a.servico else '')),
            'servicos': [{'id': s.id, 'nome': s.nome,
                          'preco': float(s.preco or 0),
                          'dur': (s.duracao_horas or 1) * 60 + (s.duracao_minutos or 0)}
                         for s in a.servicos_lista],
            'vp_item_id':      a.venda_pacote_item_id,
            'hora_inicio':     a.hora_inicio.strftime('%H:%M'),
            'duracao_min':     a.duracao_min,
            'hora_fim':        a.hora_fim.strftime('%H:%M'),
            'status':          a.status,
            'observacoes':     a.observacoes or '',
            'como_conheceu':   a.como_conheceu or '',
            'lembrete_wa':     a.lembrete_wa,
            'unidade_id':      a.unidade_id,
            'comanda_id':      a.comanda.id     if a.comanda else None,
            'comanda_status':  a.comanda.status if a.comanda else None,
        } for a in ags],
        'bloqueios': [{
            'id':              b.id,
            'profissional_id': b.profissional_id,
            'data_inicio':     b.data_inicio.isoformat(),
            'data_fim':        b.data_fim.isoformat(),
            'hora_inicio':     b.hora_inicio.strftime('%H:%M') if b.hora_inicio else None,
            'hora_fim':        b.hora_fim.strftime('%H:%M')    if b.hora_fim    else None,
            'dia_inteiro':     b.dia_inteiro,
            'motivo':          b.motivo or '',
        } for b in bls],
        'expedientes': _build_expedientes_para_data(data_sel),
    })


def _tel_normalizado_sql(coluna):
    """Mesma normalização usada nos templates (replace de '(', ')', ' ', '-')
    só que em SQL, pra poder comparar/buscar por telefone ignorando formatação."""
    return db.func.replace(db.func.replace(db.func.replace(db.func.replace(
        coluna, '(', ''), ')', ''), ' ', ''), '-', '')


def _tel_digitos(tel):
    return re.sub(r'\D', '', tel or '')


def _localizar_ou_criar_cliente_por_telefone(nome, telefone):
    """Usado ao salvar um agendamento sem cliente_id selecionado no autocomplete:
    tenta achar uma cliente já cadastrada com o mesmo telefone (ignorando
    formatação) antes de criar uma nova, pra não duplicar cadastro."""
    tel_digitos = _tel_digitos(telefone)
    if not tel_digitos:
        return None
    existente = (tq(Cliente)
                 .filter(_tel_normalizado_sql(Cliente.telefone) == tel_digitos)
                 .first())
    if existente:
        return existente
    novo = Cliente(nome=nome, telefone=telefone)
    db.session.add(novo)
    db.session.flush()
    return novo


def _build_agendamento(a):
    from datetime import date, time as _time
    data_str = request.form.get('data', '')
    hora_str = request.form.get('hora_inicio', '')
    prof_id  = request.form.get('profissional_id', '')
    nome     = request.form.get('nome_cliente', '').strip()
    if not all([data_str, hora_str, prof_id, nome]):
        flash('Preencha os campos obrigatórios: data, hora, responsável e nome do cliente.', 'error')
        return None, data_str
    try:
        data_val = date.fromisoformat(data_str)
        h, m     = map(int, hora_str.split(':'))
        hora_val = _time(h, m)
    except Exception:
        flash('Data ou hora inválida.', 'error')
        return None, data_str
    # Suporte a múltiplos serviços (servico_ids[]) com fallback para servico_id legado
    svc_ids_raw = request.form.getlist('servico_ids[]')
    if not svc_ids_raw:
        legacy = request.form.get('servico_id', '').strip()
        svc_ids_raw = [legacy] if legacy else []
    svc_ids = [int(x) for x in svc_ids_raw if x.strip().isdigit()]

    dur_form = request.form.get('duracao_min', '').strip()
    duracao  = 60

    servicos_sel = []
    for sid in svc_ids:
        s = db.session.get(Servico, sid)
        if s:
            servicos_sel.append(s)

    if not servicos_sel:
        flash('Selecione ao menos um serviço — escolha na lista e clique em "+ Adicionar Serviço".', 'error')
        return None, data_str

    if dur_form:
        try: duracao = max(15, int(dur_form))
        except ValueError: pass
    elif servicos_sel:
        duracao = sum((s.duracao_horas or 1) * 60 + (s.duracao_minutos or 0) for s in servicos_sel)

    a.nome_cliente    = nome
    a.telefone        = request.form.get('telefone', '').strip() or None
    cid = request.form.get('cliente_id', '').strip()
    if cid:
        a.cliente_id = int(cid)
    else:
        # Cliente não veio do autocomplete — procura por telefone (mesmo
        # critério usado na busca) antes de cadastrar uma nova, pra não
        # duplicar quem já existe no sistema.
        cliente = _localizar_ou_criar_cliente_por_telefone(nome, a.telefone)
        a.cliente_id = cliente.id if cliente else None
    a.profissional_id = int(prof_id)
    a.servico_id      = servicos_sel[0].id if servicos_sel else None
    a.servicos_lista  = servicos_sel
    a.data            = data_val
    a.hora_inicio     = hora_val
    a.duracao_min     = max(15, duracao)
    a.status          = request.form.get('status', 'agendado')
    a.observacoes     = request.form.get('observacoes', '').strip() or None
    a.como_conheceu   = request.form.get('como_conheceu', '').strip() or None
    a.lembrete_wa     = bool(request.form.get('lembrete_wa'))
    uid = request.form.get('unidade_id', '')
    a.unidade_id = int(uid) if uid else None
    vpid = request.form.get('vp_item_id', '').strip()
    a.venda_pacote_item_id = int(vpid) if vpid and vpid.isdigit() else None
    return a, data_str


# ── Histórico de alterações da agenda ───────────────────────────────────────
# Qualquer perfil pode criar/editar/excluir/mudar status de qualquer
# agendamento (ver agenda_novo/agenda_editar/agenda_excluir/agenda_status
# logo abaixo — não há mais restrição por agenda_scope() nessas ações, só na
# visualização da agenda, que já era livre). Em troca, toda alteração grava
# uma linha em AgendamentoHistorico pra sempre dar pra saber quem fez o quê.

_LABELS_HISTORICO_AGENDAMENTO = {
    'cliente': 'Cliente', 'profissional': 'Profissional', 'data': 'Data',
    'hora': 'Horário', 'servicos': 'Serviço(s)', 'status': 'Status',
}


def _snapshot_agendamento(a):
    """Resumo legível dos principais campos de um agendamento, usado pra
    montar a descrição gravada no histórico."""
    prof = db.session.get(Profissional, a.profissional_id) if a.profissional_id else None
    servicos = ', '.join(s.nome for s in (a.servicos_lista or [])) or (a.servico.nome if a.servico else '—')
    return {
        'cliente':       a.nome_cliente or '—',
        'profissional':  prof.nome if prof else '—',
        'data':          a.data.strftime('%d/%m/%Y') if a.data else '—',
        'hora':          a.hora_inicio.strftime('%H:%M') if a.hora_inicio else '—',
        'servicos':      servicos,
        'status':        dict(AGENDAMENTO_STATUS).get(a.status, a.status),
    }


def _descricao_snapshot(a):
    s = _snapshot_agendamento(a)
    return (f"Cliente: {s['cliente']} · Profissional: {s['profissional']} · "
            f"{s['data']} {s['hora']} · Serviço(s): {s['servicos']}")


def _descricao_diferencas(antes, depois):
    """Compara dois snapshots de _snapshot_agendamento e descreve só os
    campos que realmente mudaram, pra não poluir o histórico com
    "Profissional: Fulana → Fulana" quando nada daquele campo mudou."""
    mudancas = [f'{_LABELS_HISTORICO_AGENDAMENTO[k]}: {antes[k]} → {depois[k]}'
                for k in _LABELS_HISTORICO_AGENDAMENTO if antes.get(k) != depois.get(k)]
    return ' · '.join(mudancas) if mudancas else 'Nenhum campo alterado'


def _registrar_historico_agendamento(agendamento_id, cliente_nome, data_agendamento, acao, descricao):
    db.session.add(AgendamentoHistorico(
        empresa_id=g.get('empresa_id'),
        agendamento_id=agendamento_id,
        cliente_nome=cliente_nome,
        data_agendamento=data_agendamento,
        acao=acao,
        descricao=descricao,
        usuario_id=current_user.id if current_user.is_authenticated else None,
        usuario_nome=current_user.name if current_user.is_authenticated else None,
    ))


def _find_expediente_conflict(profissional_id, data, hora_inicio, duracao_min):
    """Retorna mensagem de erro se o horário está fora do expediente do profissional, ou None."""
    from datetime import timedelta, datetime as _dt
    prof = db.session.get(Profissional, profissional_id)
    if not prof or not prof.expediente_id:
        return None  # sem expediente vinculado = sem restrição
    dow = data.isoweekday() % 7
    dia = ExpedienteDia.query.filter_by(
        expediente_id=prof.expediente_id, dia_semana=dow
    ).first()
    if not dia:
        return 'Profissional não trabalha neste dia'
    ag_ini = _dt.combine(data, hora_inicio)
    ag_fim = ag_ini + timedelta(minutes=duracao_min)
    ex_ini = _dt.combine(data, dia.hora_inicio)
    ex_fim = _dt.combine(data, dia.hora_fim)
    if ag_ini < ex_ini or ag_fim > ex_fim:
        return 'Fora do horário de expediente do profissional'
    if dia.almoco_inicio and dia.almoco_fim:
        al_ini = _dt.combine(data, dia.almoco_inicio)
        al_fim = _dt.combine(data, dia.almoco_fim)
        if ag_ini < al_fim and ag_fim > al_ini:
            return 'Horário de almoço do profissional'
    return None


def _find_escala_conflict(profissional_id, unidade_id, data):
    """Retorna mensagem de erro se o profissional está escalado para outra unidade nesta data, ou None."""
    escalas = EscalaProfissionalUnidade.query.filter(
        EscalaProfissionalUnidade.profissional_id == profissional_id,
        EscalaProfissionalUnidade.data_inicio <= data,
        EscalaProfissionalUnidade.data_fim    >= data,
    ).all()
    for e in escalas:
        if e.unidade_id != unidade_id:
            return (f'Profissional escalado para {e.unidade.nome} de '
                    f'{e.data_inicio.strftime("%d/%m/%Y")} a {e.data_fim.strftime("%d/%m/%Y")}')
    return None


def _find_bloqueio_conflict(profissional_id, data, hora_inicio, duracao_min, exclude_ag_id=None):
    """Retorna o primeiro BloqueioAgenda que conflita com o horário proposto, ou None."""
    from datetime import timedelta, datetime as _dt
    candidates = tq(BloqueioAgenda).filter(
        BloqueioAgenda.data_inicio <= data,
        BloqueioAgenda.data_fim    >= data,
        db.or_(
            BloqueioAgenda.profissional_id == profissional_id,
            BloqueioAgenda.profissional_id.is_(None),
        )
    ).all()
    dow = data.isoweekday() % 7  # 0=domingo..6=sábado, mesma convenção de DIAS_SEMANA
    for bl in candidates:
        dias = _parse_dias_semana(bl.dias_semana)
        if dias is not None and dow not in dias:
            continue
        if bl.dia_inteiro:
            return bl
        if bl.hora_inicio is None or bl.hora_fim is None:
            continue
        ag_ini = _dt.combine(data, hora_inicio)
        ag_fim = ag_ini + timedelta(minutes=duracao_min)
        bl_ini = _dt.combine(data, bl.hora_inicio)
        bl_fim = _dt.combine(data, bl.hora_fim)
        if ag_ini < bl_fim and ag_fim > bl_ini:
            return bl
    return None


def _pode_encaixar_agendamento():
    """Qualquer perfil autenticado pode criar um agendamento sobreposto a
    outro já existente pra mesma profissional ("encaixe", ex: cliente em
    pausa de produto químico enquanto a profissional atende outra) — todo
    perfil hoje pode criar/editar qualquer agendamento (ver
    AgendamentoHistorico, que registra quem fez cada alteração), então não
    há mais exceção aqui. Só o agendamento online (cliente externo, sem
    login) nunca pode; essa regra não passa por aqui, é outro caminho de
    código (public/availability.py) que sempre bloqueia, sem exceção."""
    return True


def _find_encaixe_bloqueado(profissional_id, data, hora_inicio, duracao_min, exclude_ag_id=None):
    """Retorna o Agendamento conflitante quando quem está criando/editando
    NÃO pode encaixar (ver _pode_encaixar_agendamento) e o horário já está
    ocupado pra essa profissional — ou None (sem conflito, ou tem permissão
    de encaixe e o conflito é permitido)."""
    if _pode_encaixar_agendamento():
        return None
    from public.availability import _find_agendamento_overlap  # import local — public/availability.py já importa de admin/routes.py, módulo-level criaria ciclo
    agendamentos_do_dia = tq(Agendamento).filter(
        Agendamento.profissional_id == profissional_id,
        Agendamento.data == data,
        Agendamento.status != 'cancelado',
    ).all()
    return _find_agendamento_overlap(profissional_id, data, hora_inicio, duracao_min,
                                      agendamentos_do_dia, exclude_ag_id=exclude_ag_id)


@admin_bp.route('/agenda/novo', methods=['POST'])
@login_required
def agenda_novo():
    # Qualquer perfil autenticado pode criar agendamento pra qualquer
    # profissional (ver AgendamentoHistorico abaixo, que registra quem fez
    # o quê) — agenda_scope() não restringe mais essa ação.
    a, data_str = _build_agendamento(Agendamento())
    if a is None:
        return redirect(url_for('admin.agenda', data=data_str))
    # A partir daqui `_build_agendamento` já pode ter dado flush numa Cliente
    # nova (telefone sem correspondência cadastrada) — qualquer saída sem
    # salvar o agendamento precisa desfazer isso, senão a cliente fica
    # registrada mesmo sem o agendamento ter sido criado.
    # Expediente (dias/horários de trabalho cadastrados) só restringe o
    # agendamento online — recepção e profissional podem agendar fora dele
    # pelo painel interno. Bloqueio manual e escala por unidade continuam
    # valendo pra qualquer canal.
    if a.unidade_id:
        escala_err = _find_escala_conflict(a.profissional_id, a.unidade_id, a.data)
        if escala_err:
            db.session.rollback()
            flash(f'Não é possível agendar: {escala_err}.', 'error')
            return redirect(url_for('admin.agenda', data=data_str))
    conflict = _find_bloqueio_conflict(a.profissional_id, a.data, a.hora_inicio, a.duracao_min)
    if conflict:
        db.session.rollback()
        flash(f'Não é possível agendar: {conflict.motivo or "Horário bloqueado"}.', 'error')
        return redirect(url_for('admin.agenda', data=data_str))
    encaixe_bloqueado = _find_encaixe_bloqueado(a.profissional_id, a.data, a.hora_inicio, a.duracao_min)
    if encaixe_bloqueado:
        db.session.rollback()
        flash('Não é possível agendar: já existe um agendamento nesse horário pra essa profissional.', 'error')
        return redirect(url_for('admin.agenda', data=data_str))
    db.session.add(a)
    db.session.flush()  # garante a.id pro histórico abaixo
    _registrar_historico_agendamento(a.id, a.nome_cliente, a.data, 'criado', _descricao_snapshot(a))
    db.session.commit()
    flash('Agendamento criado com sucesso.', 'success')
    return redirect(url_for('admin.agenda', data=data_str))


@admin_bp.route('/agenda/<int:ag_id>/editar', methods=['POST'])
@login_required
def agenda_editar(ag_id):
    # Qualquer perfil autenticado pode editar o agendamento de qualquer
    # profissional (ver AgendamentoHistorico abaixo).
    a_orig = db.get_or_404(Agendamento, ag_id)
    antes = _snapshot_agendamento(a_orig)
    orig_date = a_orig.data.isoformat()
    data_antes, hora_antes = a_orig.data, a_orig.hora_inicio
    a, data_str = _build_agendamento(a_orig)
    if a is None:
        return redirect(url_for('admin.agenda', data=orig_date))
    if a.data != data_antes or a.hora_inicio != hora_antes:
        # Remarcação: o lembrete já enviado (se houve) valia pro horário
        # antigo — precisa poder disparar de novo pro horário novo.
        a.lembrete_enviado = False
    # A partir daqui `_build_agendamento` já pode ter dado flush numa Cliente
    # nova (telefone sem correspondência cadastrada) além das mudanças em
    # `a` (mesmo objeto de `a_orig`) — qualquer saída sem salvar a edição
    # precisa desfazer os dois, senão algo fica persistido sem o commit.
    # Expediente só restringe o agendamento online (ver comentário em
    # agenda_novo) — não barra edição feita pelo painel interno.
    if a.unidade_id:
        escala_err = _find_escala_conflict(a.profissional_id, a.unidade_id, a.data)
        if escala_err:
            db.session.rollback()
            flash(f'Não é possível agendar: {escala_err}.', 'error')
            return redirect(url_for('admin.agenda', data=data_str))
    conflict = _find_bloqueio_conflict(a.profissional_id, a.data, a.hora_inicio, a.duracao_min)
    if conflict:
        db.session.rollback()
        flash(f'Não é possível agendar: {conflict.motivo or "Horário bloqueado"}.', 'error')
        return redirect(url_for('admin.agenda', data=data_str))
    encaixe_bloqueado = _find_encaixe_bloqueado(a.profissional_id, a.data, a.hora_inicio, a.duracao_min,
                                                 exclude_ag_id=ag_id)
    if encaixe_bloqueado:
        # rollback: os checks acima (bloqueio/escala) já podem ter disparado
        # autoflush das mudanças de `a` (mesmo objeto de `a_orig`, já
        # anexado à sessão) antes de chegar aqui — sem isso, a edição
        # bloqueada vazava pro banco mesmo sem commit explícito nenhum.
        db.session.rollback()
        flash('Não é possível agendar: já existe um agendamento nesse horário pra essa profissional.', 'error')
        return redirect(url_for('admin.agenda', data=data_str))
    depois = _snapshot_agendamento(a)
    _registrar_historico_agendamento(a.id, a.nome_cliente, a.data, 'editado', _descricao_diferencas(antes, depois))
    db.session.commit()
    flash('Agendamento atualizado.', 'success')
    return redirect(url_for('admin.agenda', data=data_str))


@admin_bp.route('/agenda/<int:ag_id>/excluir', methods=['POST'])
@login_required
def agenda_excluir(ag_id):
    # Qualquer perfil autenticado pode excluir o agendamento de qualquer
    # profissional (ver AgendamentoHistorico abaixo).
    a = db.get_or_404(Agendamento, ag_id)
    data_str = a.data.isoformat()
    _registrar_historico_agendamento(a.id, a.nome_cliente, a.data, 'excluido', _descricao_snapshot(a))
    db.session.delete(a)
    db.session.commit()
    flash('Agendamento excluído.', 'success')
    return redirect(url_for('admin.agenda', data=data_str))


@admin_bp.route('/agenda/<int:ag_id>/status', methods=['POST'])
@login_required
def agenda_status(ag_id):
    # Qualquer perfil autenticado pode mudar o status de qualquer
    # agendamento (ver AgendamentoHistorico abaixo).
    a = db.get_or_404(Agendamento, ag_id)
    data = request.get_json(silent=True) or {}
    novo = data.get('status') or request.form.get('status', '')
    if novo not in {'agendado', 'confirmado', 'concluido', 'cancelado', 'faltou'}:
        return jsonify({'ok': False}), 400
    antigo = a.status
    a.status = novo
    if antigo != novo:
        labels = dict(AGENDAMENTO_STATUS)
        _registrar_historico_agendamento(
            a.id, a.nome_cliente, a.data, 'status',
            f'Status: {labels.get(antigo, antigo)} → {labels.get(novo, novo)}')
    db.session.commit()
    return jsonify({'ok': True, 'status': a.status})


_HISTORICO_AGENDA_ACOES = [
    ('criado',   'Criado'),
    ('editado',  'Editado'),
    ('status',   'Status alterado'),
    ('excluido', 'Excluído'),
]
_HISTORICO_AGENDA_PER_PAGE_OPTIONS = [25, 50, 100, 200]


@admin_bp.route('/agenda/historico')
@login_required
def agenda_historico():
    """Lista de quem criou/editou/excluiu agendamentos ou mudou status —
    como agora qualquer perfil pode alterar a agenda de qualquer
    profissional (ver agenda_novo/agenda_editar/agenda_excluir/
    agenda_status), esta tela é o jeito de identificar quem fez cada
    alteração. Só administrador enxerga (é uma tela de auditoria)."""
    if not is_administrador():
        abort(403)
    from datetime import date as _date, datetime as _dt, timedelta as _td

    dt_ini_s     = request.args.get('dt_ini', '')
    dt_fim_s     = request.args.get('dt_fim', '')
    usuario_id_s = request.args.get('usuario_id', '').strip()
    acao_f       = request.args.get('acao', '').strip()

    q = tq(AgendamentoHistorico)
    try:
        if dt_ini_s:
            q = q.filter(AgendamentoHistorico.criado_em >= _dt.combine(_date.fromisoformat(dt_ini_s), _dt.min.time()))
        if dt_fim_s:
            q = q.filter(AgendamentoHistorico.criado_em < _dt.combine(_date.fromisoformat(dt_fim_s), _dt.min.time()) + _td(days=1))
    except ValueError:
        pass
    if usuario_id_s.isdigit():
        q = q.filter(AgendamentoHistorico.usuario_id == int(usuario_id_s))
    if acao_f in dict(_HISTORICO_AGENDA_ACOES):
        q = q.filter(AgendamentoHistorico.acao == acao_f)

    try:
        per_page = int(request.args.get('per_page', 50))
    except (ValueError, TypeError):
        per_page = 50
    if per_page not in _HISTORICO_AGENDA_PER_PAGE_OPTIONS:
        per_page = 50
    try:
        page = max(1, int(request.args.get('page', 1)))
    except (ValueError, TypeError):
        page = 1

    pagination = q.order_by(AgendamentoHistorico.criado_em.desc()).paginate(page=page, per_page=per_page, error_out=False)
    usuarios = tq(User).order_by(User.name).all()

    return render_template('admin/agenda_historico.html',
        historicos=pagination.items, pagination=pagination,
        per_page=per_page, per_page_options=_HISTORICO_AGENDA_PER_PAGE_OPTIONS,
        acoes=_HISTORICO_AGENDA_ACOES, usuarios=usuarios,
        dt_ini=dt_ini_s, dt_fim=dt_fim_s, usuario_id_f=usuario_id_s, acao_f=acao_f)


def _add_servicos_agendamento_comanda(comanda, agendamento):
    """Adiciona itens na comanda para todos os serviços do agendamento."""
    from decimal import Decimal
    servicos = list(agendamento.servicos_lista or [])
    if not servicos and agendamento.servico:
        servicos = [agendamento.servico]

    vp_item_id = agendamento.venda_pacote_item_id
    vpi = db.session.get(VendaPacoteItem, vp_item_id) if vp_item_id else None

    # Fallback: se não há serviço vinculado mas há item de pacote, usa o serviço do pacote
    if not servicos and vpi and vpi.servico:
        servicos = [vpi.servico]

    total_pacote = Decimal('0')  # acumula valor das sessões de pacote para desconto automático

    for i, s in enumerate(servicos):
        # Aplica venda_pacote_item_id apenas no primeiro serviço (o da sessão)
        vp_id = vp_item_id if i == 0 else None

        if vp_id and vpi:
            # Valor real da sessão (base de comissão do profissional)
            # O cliente já pagou via comanda do pacote, o desconto será aplicado abaixo
            valor_sessao = (
                vpi.pacote_item.valor_unitario
                if vpi.pacote_item and vpi.pacote_item.valor_unitario
                else (s.preco or Decimal('0'))
            )
            descricao = f'Sessão de pacote: {s.nome}'
            total_pacote += valor_sessao
        else:
            valor_sessao = s.preco or Decimal('0')
            descricao = s.nome

        db.session.add(ComandaItem(
            comanda_id=comanda.id,
            servico_id=s.id,
            descricao=descricao,
            valor=valor_sessao,
            quantidade=1,
            profissional_id=agendamento.profissional_id,
            comissao_valor=s.comissao_valor,
            comissao_tipo=s.comissao_tipo or '%',
            venda_pacote_item_id=vp_id,
        ))

    # Aplica desconto igual ao valor das sessões de pacote:
    # garante Resta a Pagar = 0 (cliente pagou via comanda do pacote)
    # sem afetar a base de comissão do profissional
    if total_pacote > 0:
        comanda.desconto = (comanda.desconto or Decimal('0')) + total_pacote

    # Incrementa sessão usada se veio de pacote (em agenda_faturar, que não passa pelo comanda_update)
    if vpi:
        if vpi.quantidade_usada < vpi.quantidade_total:
            vpi.quantidade_usada += 1
            if vpi.venda.sessoes_restantes <= 0:
                vpi.venda.status = 'concluido'


def _sync_servicos_agendamento_comanda(comanda, agendamento):
    """A comanda é montada a partir dos serviços do agendamento só uma vez,
    na hora em que é criada (_add_servicos_agendamento_comanda). Se depois
    disso o agendamento for editado — por exemplo, o serviço foi esquecido
    na hora de agendar e só adicionado depois —, a comanda já existente
    nunca ficava sabendo: reabrir "Faturar" devolvia a mesma comanda, sem o
    serviço novo. Esta função roda sempre que uma comanda já existente é
    reaberta e completa os itens que estiverem faltando, sem duplicar os
    que já estão lá nem mexer em itens extras (produtos, serviços avulsos
    etc) que o usuário tenha adicionado manualmente na própria comanda."""
    from decimal import Decimal
    if comanda.status != 'aberta':
        return  # já fechada/paga — editar o agendamento não deve alterar o faturado
    servicos = list(agendamento.servicos_lista or [])
    if not servicos and agendamento.servico:
        servicos = [agendamento.servico]
    if not servicos:
        return
    ja_tem = {i.servico_id for i in comanda.itens if i.servico_id}
    faltando = [s for s in servicos if s.id not in ja_tem]
    if not faltando:
        return
    for s in faltando:
        db.session.add(ComandaItem(
            comanda_id=comanda.id, servico_id=s.id, descricao=s.nome,
            valor=s.preco or Decimal('0'), quantidade=1,
            profissional_id=agendamento.profissional_id,
            comissao_valor=s.comissao_valor, comissao_tipo=s.comissao_tipo or '%',
        ))
    db.session.commit()


@admin_bp.route('/agenda/<int:ag_id>/faturar', methods=['POST'])
@login_required
def agenda_faturar(ag_id):
    from datetime import date
    from sqlalchemy import func
    fin_scope = financeiro_scope()
    if fin_scope == 'none':
        abort(403)
    scope = agenda_scope()
    if scope == 'own_ro':
        abort(403)
    a = db.get_or_404(Agendamento, ag_id)
    if scope == 'own':
        prof = current_profissional()
        if not prof or a.profissional_id != prof.id:
            abort(403)
    if a.comanda:
        _check_financeiro_scope(a.comanda)
        _sync_servicos_agendamento_comanda(a.comanda, a)
        return redirect(url_for('admin.comanda_detalhe', comanda_id=a.comanda.id))
    if not financeiro_pode_acessar(a):
        abort(403)
    codigo = _next_codigo()
    c = Comanda(
        codigo=codigo, data=a.data,
        cliente_id=a.cliente_id, nome_cliente=a.nome_cliente,
        agendamento_id=a.id, profissional_id=a.profissional_id,
        unidade_id=a.unidade_id, status='aberta',
    )
    db.session.add(c)
    db.session.flush()
    _add_servicos_agendamento_comanda(c, a)
    a.status = 'concluido'
    db.session.commit()
    return redirect(url_for('admin.comanda_detalhe', comanda_id=c.id))


# ── Financeiro ────────────────────────────────────────────────────────────────

def _next_codigo():
    from sqlalchemy import func
    q = db.session.query(func.max(Comanda.codigo))
    eid = g.get('empresa_id')
    if eid:
        q = q.filter(Comanda.empresa_id == eid)
    return (q.scalar() or 0) + 1


def _check_financeiro_scope(c=None):
    """Bloqueia conforme o escopo financeiro do usuário logado. Com 'c'
    informado (Comanda ou Agendamento), também bloqueia quando o escopo é
    'limited' e não é do dia, ou 'own' e não é do profissional logado."""
    if not financeiro_pode_acessar(c):
        abort(403)


def _financeiro_mensagem_bloqueio():
    """Explica a regra de negócio por trás do bloqueio de financeiro_pode_acessar,
    em vez do 403 genérico, pra quem recebe o bloqueio entender o motivo
    (perfil Recepção só mexe em comandas do dia de hoje; perfil Profissional
    só nas próprias)."""
    scope = financeiro_scope()
    if scope == 'none':
        return ('Seu perfil de acesso não permite abrir comandas ou lançar pagamentos. '
                'Fale com a administração se precisar desse acesso.')
    if scope == 'limited':
        return ('Seu perfil (Recepção) só permite abrir ou lançar pagamento em comandas '
                'do dia de hoje. Para uma comanda de outra data, peça a alguém com perfil '
                'Profissional (responsável por ela) ou Administrador.')
    if scope == 'own':
        return ('Seu perfil só permite mexer nas próprias comandas. Para a comanda de '
                'outra profissional, peça a ela ou a alguém com perfil Administrador.')
    return 'Seu perfil de acesso não permite esta ação.'


def _financeiro_scope_bloqueado_json(c=None):
    """Para endpoints JSON do modal de comanda: retorna a response (com
    mensagem explicativa, mesma chave 'error' que os demais erros desses
    endpoints já usam) se o usuário não tiver acesso financeiro a `c`, ou
    None se tiver acesso — quem chamar segue o fluxo normal nesse caso."""
    if financeiro_pode_acessar(c):
        return None
    return jsonify({'ok': False, 'error': _financeiro_mensagem_bloqueio()})


@admin_bp.route('/financeiro')
@login_required
def financeiro():
    from datetime import date, timedelta
    from sqlalchemy import func
    hoje = date.today()
    mes_ini = hoje.replace(day=1)

    # Totais do mês
    # Métricas e recentes consideram apenas comandas fechadas
    _fechada = Comanda.status == 'fechada'
    _eid = g.get('empresa_id')
    _ec = (Comanda.empresa_id == _eid,) if _eid else ()
    _er = (RecebimentoCliente.empresa_id == _eid,) if _eid else ()

    pag_mes = db.session.query(
        func.sum(PagamentoComanda.valor)
    ).join(Comanda).filter(
        _fechada, Comanda.data >= mes_ini, Comanda.data <= hoje, *_ec
    ).scalar() or 0
    rec_mes = db.session.query(
        func.sum(RecebimentoCliente.valor)
    ).filter(
        RecebimentoCliente.data >= mes_ini, RecebimentoCliente.data <= hoje, *_er
    ).scalar() or 0
    fat_mes = float(pag_mes) + float(rec_mes)

    abertas = tq(Comanda).filter_by(status='aberta').count()

    pag_hoje = db.session.query(
        func.sum(PagamentoComanda.valor)
    ).join(Comanda).filter(_fechada, Comanda.data == hoje, *_ec).scalar() or 0
    rec_hoje = db.session.query(
        func.sum(RecebimentoCliente.valor)
    ).filter(RecebimentoCliente.data == hoje, *_er).scalar() or 0
    fat_hoje = float(pag_hoje) + float(rec_hoje)

    # Últimos 14 dias para o gráfico
    dias = [(hoje - timedelta(days=i)) for i in range(13, -1, -1)]
    fat_dias = _faturamento_por_dia(dias[0], hoje)
    chart_labels = [d.strftime('%d/%m') for d in dias]
    chart_values = [fat_dias.get(d, 0) for d in dias]

    # Por forma de pagamento (mês) — comandas + recebimentos avulsos
    forma_map = dict(FORMA_PAGAMENTO)
    totais_forma: dict = {}
    pf_rows = db.session.query(
        PagamentoComanda.forma_pagamento,
        func.sum(PagamentoComanda.valor).label('total')
    ).join(Comanda).filter(
        _fechada, Comanda.data >= mes_ini, *_ec
    ).group_by(PagamentoComanda.forma_pagamento).all()
    for f, t in pf_rows:
        totais_forma[f] = totais_forma.get(f, 0) + float(t or 0)
    rec_forma_rows = db.session.query(
        RecebimentoCliente.forma_pagamento,
        func.sum(RecebimentoCliente.valor).label('total')
    ).filter(RecebimentoCliente.data >= mes_ini, *_er).group_by(
        RecebimentoCliente.forma_pagamento).all()
    for f, t in rec_forma_rows:
        totais_forma[f] = totais_forma.get(f, 0) + float(t or 0)
    por_forma = [{'forma': forma_map.get(f, f), 'total': t}
                 for f, t in sorted(totais_forma.items(), key=lambda x: -x[1])]

    # Últimas comandas fechadas
    recentes = tq(Comanda).filter(_fechada).order_by(
        Comanda.data.desc(), Comanda.id.desc()).limit(10).all()

    return render_template('admin/financeiro_index.html',
        fat_mes=fat_mes, abertas=abertas, fat_hoje=fat_hoje,
        chart_labels=chart_labels, chart_values=chart_values,
        por_forma=por_forma, recentes=recentes,
    )


@admin_bp.route('/financeiro/comandas', methods=['GET', 'POST'])
@login_required
def financeiro_comandas():
    from datetime import date, timedelta

    scope = financeiro_scope()
    if scope == 'none':
        abort(403)

    if request.method == 'POST':
        if scope != 'full':
            abort(403)
        ids = request.form.getlist('ids')
        if ids:
            for cid in ids:
                c = db.session.get(Comanda, int(cid))
                if c:
                    db.session.delete(c)
            db.session.commit()
            flash(f'{len(ids)} comanda(s) removida(s).', 'success')
        return redirect(url_for('admin.financeiro_comandas'))

    resp_q   = request.args.get('responsavel', '').strip()
    cliente_q= request.args.get('cliente', '').strip()
    dt_ini   = request.args.get('dt_ini', '')
    dt_fim   = request.args.get('dt_fim', '')
    status_f = request.args.get('status', '')

    q = tq(Comanda)
    if resp_q:
        q = q.join(Comanda.profissional).filter(Profissional.nome.ilike(f'%{resp_q}%'))
    if cliente_q:
        q = q.filter(Comanda.nome_cliente.ilike(f'%{cliente_q}%'))
    if dt_ini:
        try: q = q.filter(Comanda.data >= date.fromisoformat(dt_ini))
        except ValueError: pass
    if dt_fim:
        try: q = q.filter(Comanda.data <= date.fromisoformat(dt_fim))
        except ValueError: pass
    if status_f:
        q = q.filter(Comanda.status == status_f)
    if scope == 'limited':
        q = q.filter(Comanda.data == date.today())
    elif scope == 'own':
        prof = current_profissional()
        q = q.filter(Comanda.profissional_id == (prof.id if prof else -1))

    hoje  = date.today()
    if scope == 'limited':
        d_ini = d_fim = hoje.isoformat()
    else:
        d_ini = dt_ini or hoje.isoformat()
        d_fim = dt_fim or (hoje + timedelta(days=30)).isoformat()

    comandas = q.order_by(Comanda.data.desc(), Comanda.id.desc()).all()
    return render_template('admin/financeiro_comandas.html',
        comandas=comandas, resp_q=resp_q, cliente_q=cliente_q,
        dt_ini=d_ini, dt_fim=d_fim, status_f=status_f)


def _reconciliar_saldo_ajustado(c, novo_saldo):
    """Sincroniza c.saldo_ajustado e o saldo da cliente vinculada com
    `novo_saldo` (quanto da comanda está transferido pro saldo da cliente
    agora — positivo = dívida, negativo = crédito, 0 = nada). Só aplica a
    DIFERENÇA (delta) em relação ao que já estava transferido antes, nunca
    o valor absoluto de novo — chamar isso mais de uma vez (ex: fechar e
    depois registrar outro pagamento na mesma comanda já fechada) sem ser
    delta-aware deixava uma "dívida transferida" obsoleta no saldo da
    cliente mesmo com a comanda 100% paga (bug relatado: usuária fechou a
    comanda com saldo devedor, a dívida foi transferida pro saldo dela, e
    depois um pagamento cobrindo o total não atualizava esse saldo — a
    comanda mostrava R$0,00 de saldo, mas o banner de dívida transferida e
    o saldo da cliente continuavam acusando os R$100,00 antigos).

    Chamado em todo ponto que fecha, reabre ou muda o saldo de uma comanda
    já fechada: _fechar_comanda, _reabrir_comanda, _save_comanda e qualquer
    rota que registra pagamento numa comanda que já está fechada."""
    from decimal import Decimal
    if not c.cliente_id:
        c.saldo_ajustado = novo_saldo if novo_saldo else None
        return
    antigo = c.saldo_ajustado if c.saldo_ajustado is not None else Decimal('0')
    delta = novo_saldo - antigo
    if delta != 0:
        cl = c.cliente or db.session.get(Cliente, c.cliente_id)
        if cl:
            cl.saldo = (cl.saldo or Decimal('0')) - delta
    c.saldo_ajustado = novo_saldo if novo_saldo else None


def _fechar_comanda(c, saldo_override=None):
    saldo_rest = saldo_override if saldo_override is not None else c.saldo
    _reconciliar_saldo_ajustado(c, saldo_rest)
    c.status = 'fechada'
    _sync_conta_receber(c)


def _reabrir_comanda(c):
    _reconciliar_saldo_ajustado(c, 0)
    _reverter_cashback(c)
    c.status = 'aberta'


def _data_mais_30_dias(d):
    return d + timedelta(days=30)


def _reverter_cashback(c):
    """Desfaz os dois efeitos de cashback desta comanda: apaga o cashback
    que ela gerou (se gerou) e devolve (usado=False) o cashback que ela
    consumiu de volta pra cliente (se usou) — chamado ao reabrir ou excluir
    a comanda, nos dois casos porque os efeitos não fazem mais sentido."""
    gerado = CashbackCliente.query.filter_by(comanda_gerador_id=c.id).first()
    if gerado:
        db.session.delete(gerado)
    for cb in CashbackCliente.query.filter_by(comanda_uso_id=c.id).all():
        cb.usado = False
        cb.comanda_uso_id = None
    c.cashback_gerar = False
    c.cashback_gerar_percentual = None
    c.cashback_usar_percentual = None
    c.cashback_usar_valor = None


def _processar_cashback(c):
    """Lê cashback_gerar/cashback_gerar_percentual/cashback_usar do form e
    aplica os dois efeitos independentes (uma comanda pode gerar E usar
    cashback ao mesmo tempo) — só chamado quando c.status == 'fechada'
    (ver _save_comanda). Ambos são idempotentes: resalvar a mesma comanda
    sem mudar nada não duplica nem re-executa o que já foi feito."""
    from decimal import Decimal, InvalidOperation
    valor_liquido = c.valor_total - (c.desconto or Decimal('0'))

    # ── Resgatar (usar) o cashback já acumulado da cliente nesta comanda ──
    # Calculado ANTES de "gerar" abaixo, pra não deixar a cliente resgatar
    # na mesma hora o cashback que essa própria comanda está gerando.
    quer_usar   = bool(request.form.get('cashback_usar')) and bool(c.cliente_id)
    ja_aplicado = CashbackCliente.query.filter_by(comanda_uso_id=c.id).first() is not None
    if quer_usar and not ja_aplicado:
        cliente = c.cliente or db.session.get(Cliente, c.cliente_id)
        pct_disp = cliente.cashback_percentual_disponivel if cliente else Decimal('0')
        if pct_disp > 0:
            for cb in cliente._cashbacks_validos():
                cb.usado = True
                cb.comanda_uso_id = c.id
            c.cashback_usar_percentual = pct_disp
            c.cashback_usar_valor = (valor_liquido * pct_disp / Decimal('100')).quantize(Decimal('0.01'))
    elif not quer_usar and ja_aplicado:
        for cb in CashbackCliente.query.filter_by(comanda_uso_id=c.id).all():
            cb.usado = False
            cb.comanda_uso_id = None
        c.cashback_usar_percentual = None
        c.cashback_usar_valor = None

    # ── Gerar (conceder) cashback desta comanda pra cliente ──
    quer_gerar = bool(request.form.get('cashback_gerar')) and bool(c.cliente_id)
    pct_gerar = None
    if quer_gerar:
        try:
            pct_gerar = Decimal(_parse_valor_br(request.form.get('cashback_gerar_percentual', '')))
        except InvalidOperation:
            pct_gerar = None
        if not pct_gerar or pct_gerar <= 0:
            quer_gerar = False
            pct_gerar = None

    entrada_gerada = CashbackCliente.query.filter_by(comanda_gerador_id=c.id).first()
    if quer_gerar:
        valor_ger = (valor_liquido * pct_gerar / Decimal('100')).quantize(Decimal('0.01'))
        if entrada_gerada:
            entrada_gerada.percentual = pct_gerar
            entrada_gerada.valor_gerado = valor_ger
            entrada_gerada.criado_em = c.data
            entrada_gerada.data_expiracao = _data_mais_30_dias(c.data)
        else:
            db.session.add(CashbackCliente(
                empresa_id=c.empresa_id, cliente_id=c.cliente_id, comanda_gerador_id=c.id,
                percentual=pct_gerar, valor_gerado=valor_ger,
                criado_em=c.data, data_expiracao=_data_mais_30_dias(c.data),
            ))
        c.cashback_gerar = True
        c.cashback_gerar_percentual = pct_gerar
    else:
        if entrada_gerada:
            db.session.delete(entrada_gerada)
        c.cashback_gerar = False
        c.cashback_gerar_percentual = None


@admin_bp.route('/financeiro/comandas/nova', methods=['GET', 'POST'])
@login_required
def comanda_nova():
    from datetime import date
    scope = financeiro_scope()
    if scope == 'none':
        abort(403)
    if request.method == 'POST':
        c = Comanda(codigo=_next_codigo())
        if _save_comanda(c):
            if scope == 'limited' and c.data != date.today():
                flash('Perfil com acesso limitado só pode criar comandas do dia de hoje.', 'error')
                return redirect(url_for('admin.comanda_nova'))
            db.session.add(c)
            db.session.commit()
            flash('Comanda criada.', 'success')
            return redirect(url_for('admin.comanda_detalhe', comanda_id=c.id))
    profs    = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()
    servicos = tq(Servico).filter_by(ativo=True).order_by(Servico.nome).all()
    produtos = tq(Produto).filter_by(ativo=True).order_by(Produto.nome).all()
    unidades = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()
    clientes = tq(Cliente).order_by(Cliente.nome).all()
    return render_template('admin/comanda_form.html',
        c=None, profs=profs, servicos=servicos, produtos=produtos, unidades=unidades,
        clientes=clientes, formas=FORMA_PAGAMENTO, hoje=date.today().isoformat())


@admin_bp.route('/financeiro/comandas/<int:comanda_id>', methods=['GET', 'POST'])
@login_required
def comanda_detalhe(comanda_id):
    from datetime import date
    c = db.get_or_404(Comanda, comanda_id)
    if not financeiro_pode_acessar(c):
        abort(403, description=_financeiro_mensagem_bloqueio())
    if request.method == 'POST':
        scope = financeiro_scope()
        if _save_comanda(c):
            if scope == 'limited' and c.data != date.today():
                db.session.rollback()
                flash('Perfil com acesso limitado só pode movimentar comandas do dia de hoje.', 'error')
                return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
            db.session.commit()
            flash('Comanda atualizada.', 'success')
            return redirect(url_for('admin.comanda_detalhe', comanda_id=c.id))
    profs    = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()
    servicos = tq(Servico).filter_by(ativo=True).order_by(Servico.nome).all()
    produtos = tq(Produto).filter_by(ativo=True).order_by(Produto.nome).all()
    unidades = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()
    clientes = tq(Cliente).order_by(Cliente.nome).all()
    return render_template('admin/comanda_form.html',
        c=c, profs=profs, servicos=servicos, produtos=produtos, unidades=unidades,
        clientes=clientes, formas=FORMA_PAGAMENTO, hoje=date.today().isoformat())


def _sync_conta_receber(c):
    """Creates/updates/cancels ContaReceber based on comanda saldo at closing."""
    from decimal import Decimal
    if c.id is None:
        return
    if c.status == 'fechada':
        saldo_dev = c.saldo
        if saldo_dev > 0:
            cr = tq(ContaReceber).filter_by(comanda_id=c.id, status='pendente').first()
            if cr:
                cr.valor = saldo_dev
                cr.cliente_id = c.cliente_id
                cr.unidade_id = c.unidade_id
            else:
                already_received = tq(ContaReceber).filter_by(
                    comanda_id=c.id, status='recebido').first()
                if not already_received:
                    db.session.add(ContaReceber(
                        descricao=f'Comanda #{c.codigo}' + (f' – {c.nome_cliente}' if c.nome_cliente else ''),
                        valor=saldo_dev,
                        vencimento=c.data,
                        cliente_id=c.cliente_id,
                        comanda_id=c.id,
                        unidade_id=c.unidade_id,
                    ))
        else:
            for cr in tq(ContaReceber).filter_by(comanda_id=c.id, status='pendente').all():
                cr.status = 'cancelado'
    else:
        for cr in tq(ContaReceber).filter_by(comanda_id=c.id, status='pendente').all():
            cr.status = 'cancelado'


def _save_comanda(c):
    from datetime import date
    data_str = request.form.get('data', '').strip()
    if not data_str:
        flash('Data é obrigatória.', 'error')
        return False
    try:
        c.data = date.fromisoformat(data_str)
    except ValueError:
        flash('Data inválida.', 'error')
        return False
    c.nome_cliente    = request.form.get('nome_cliente', '').strip() or None
    c.observacoes     = request.form.get('observacoes', '').strip() or None
    c.status          = request.form.get('status', 'aberta')
    cid = request.form.get('cliente_id', '')
    uid = request.form.get('unidade_id', '')
    pid = request.form.get('profissional_id', '')
    c.cliente_id      = int(cid) if cid else None
    c.unidade_id      = int(uid) if uid else None
    c.profissional_id = int(pid) if pid else None
    if financeiro_scope() == 'own':
        # Perfil Profissional só mexe nas próprias comandas — força o responsável
        # a ser sempre ele mesmo, ignorando o que foi submetido no formulário.
        prof = current_profissional()
        if prof:
            c.profissional_id = prof.id
    desc = _parse_valor_br(request.form.get('desconto', '0'), '0')
    try:
        from decimal import Decimal
        c.desconto = Decimal(desc)
    except Exception:
        c.desconto = 0

    # Itens: rebuild completo
    descs   = request.form.getlist('item_descricao')
    valors  = request.form.getlist('item_valor')
    qtds    = request.form.getlist('item_quantidade')
    svcs    = request.form.getlist('item_servico_id')
    prods   = request.form.getlist('item_produto_id')
    vpitems = request.form.getlist('item_venda_pacote_item_id')
    profs_i    = request.form.getlist('item_profissional_id')
    comissoes_v = request.form.getlist('item_comissao_valor')
    comissoes_t = request.form.getlist('item_comissao_tipo')

    # Rastrear quais venda_pacote_item_ids já estavam na comanda (para não decrementar duplicado)
    ids_antes = {i.venda_pacote_item_id for i in c.itens if i.venda_pacote_item_id}

    # Estoque de produtos antes do rebuild (quantidade vendida por produto_id)
    qtd_produtos_antes = defaultdict(int)
    for i in c.itens:
        if i.produto_id:
            qtd_produtos_antes[i.produto_id] += i.quantidade or 0

    c.itens.clear()

    ids_depois = set()
    qtd_produtos_depois = defaultdict(int)
    novos_itens = []
    for i, desc_i in enumerate(descs):
        desc_i = desc_i.strip()
        if not desc_i:
            continue
        try:
            from decimal import Decimal as D
            val    = D(_parse_valor_br(valors[i], '0')) if i < len(valors) else D('0')
            qtd    = int(qtds[i]) if i < len(qtds) and qtds[i] else 1
            svc_id = int(svcs[i]) if i < len(svcs) and svcs[i] else None
            prod_id = int(prods[i]) if i < len(prods) and prods[i] else None
            vp_id  = int(vpitems[i]) if i < len(vpitems) and vpitems[i] else None
            prof_id  = int(profs_i[i]) if i < len(profs_i) and profs_i[i] else None
            com_v_s  = _parse_valor_br(comissoes_v[i]) if i < len(comissoes_v) else ''
            com_v    = D(com_v_s) if com_v_s else None
            com_t    = comissoes_t[i] if i < len(comissoes_t) and comissoes_t[i] else '%'
        except Exception:
            continue
        if vp_id:
            ids_depois.add(vp_id)
        if prod_id:
            qtd_produtos_depois[prod_id] += qtd
        novos_itens.append(ComandaItem(
            descricao=desc_i, valor=val, quantidade=qtd,
            servico_id=svc_id, produto_id=prod_id, venda_pacote_item_id=vp_id, profissional_id=prof_id,
            comissao_valor=com_v, comissao_tipo=com_t))
    c.itens.extend(novos_itens)

    # Ajustar estoque de produtos (informativo: nunca bloqueia a venda, permite negativo)
    for pid in set(qtd_produtos_antes) | set(qtd_produtos_depois):
        delta = qtd_produtos_depois.get(pid, 0) - qtd_produtos_antes.get(pid, 0)
        if delta:
            produto = db.session.get(Produto, pid)
            if produto:
                produto.estoque = (produto.estoque or 0) - delta

    # Decrementar sessões para itens novos de pacote (não existiam antes)
    for vp_id in ids_depois - ids_antes:
        vpi = db.session.get(VendaPacoteItem, vp_id)
        if vpi and vpi.quantidade_usada < vpi.quantidade_total:
            vpi.quantidade_usada += 1
            if vpi.venda.sessoes_restantes <= 0:
                vpi.venda.status = 'concluido'

    # Restaurar sessões para itens de pacote removidos
    for vp_id in ids_antes - ids_depois:
        vpi = db.session.get(VendaPacoteItem, vp_id)
        if vpi and vpi.quantidade_usada > 0:
            vpi.quantidade_usada -= 1
            if vpi.venda.status == 'concluido':
                vpi.venda.status = 'ativo'

    if c.status == 'fechada' and c.saldo > 0 and not c.cliente_id:
        c.status = 'aberta'
        flash('Esta comanda ficaria com saldo devedor, mas não está vinculada a nenhum cliente '
              'cadastrado. Vincule um cliente antes de fechar, para a dívida poder ser cobrada depois.', 'error')
        return False

    if c.id is None:
        # Comanda nova (comanda_nova()) ainda não tem id — cashback precisa
        # de um comanda_gerador_id/comanda_uso_id real pra gravar qualquer
        # linha em CashbackCliente, então garante o flush antes de mexer
        # nisso logo abaixo. Itens já foram anexados a c.itens acima, vêm
        # junto em cascata.
        db.session.add(c)
        db.session.flush()

    if c.status == 'fechada':
        # Transferir saldo (positivo = dívida, negativo = crédito) para o cliente ao
        # fechar — recalculado com os itens/desconto atuais, sempre delta-aware.
        _reconciliar_saldo_ajustado(c, c.saldo)
        _processar_cashback(c)
    elif c.status == 'aberta':
        # Reverter transferência ao reabrir a comanda
        _reconciliar_saldo_ajustado(c, 0)
        _reverter_cashback(c)

    _sync_conta_receber(c)
    return True


@admin_bp.route('/financeiro/comandas/<int:comanda_id>/autosave', methods=['POST'])
@login_required
def comanda_autosave(comanda_id):
    """Salva itens e campos da comanda silenciosamente (sem flash, retorna JSON)."""
    from datetime import date
    c = db.get_or_404(Comanda, comanda_id)
    bloqueado = _financeiro_scope_bloqueado_json(c)
    if bloqueado:
        return bloqueado
    scope = financeiro_scope()
    try:
        if _save_comanda(c):
            if scope == 'limited' and c.data != date.today():
                db.session.rollback()
                return jsonify({'ok': False, 'error': 'Perfil com acesso limitado só pode movimentar comandas do dia de hoje.'})
            db.session.commit()
        return jsonify({'ok': True, 'comanda': _comanda_to_json(c)})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(exc)})


@admin_bp.route('/financeiro/comandas/<int:comanda_id>/pagamento', methods=['POST'])
@login_required
def comanda_pagamento_add(comanda_id):
    from datetime import date
    from decimal import Decimal
    c = db.get_or_404(Comanda, comanda_id)
    if not financeiro_pode_acessar(c):
        abort(403, description=_financeiro_mensagem_bloqueio())
    forma = request.form.get('forma_pagamento', '').strip()
    valor_s = _parse_valor_br(request.form.get('valor', ''))
    parcelas = request.form.get('parcelas', '1')
    if not forma or not valor_s:
        flash('Informe forma e valor do pagamento.', 'error')
        return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
    try:
        valor = Decimal(valor_s)
        if valor <= 0:
            flash('Valor deve ser positivo.', 'error')
            return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))

        saldo_antes = c.saldo  # saldo antes deste pagamento

        # Pagamento via saldo do cliente: debitar imediatamente
        if forma == 'saldo_cliente':
            if not c.cliente_id:
                flash('Vincule um cliente à comanda antes de usar saldo.', 'error')
                return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
            saldo_disp = c.cliente.saldo or Decimal('0')
            if saldo_disp <= 0:
                flash('Cliente não possui crédito disponível.', 'error')
                return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
            if valor > saldo_disp:
                flash(f'Valor excede o crédito do cliente (R$ {saldo_disp:.2f}).', 'error')
                return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
            c.cliente.saldo = saldo_disp - valor

        p = PagamentoComanda(
            comanda_id=c.id, forma_pagamento=forma, valor=valor,
            parcelas=int(parcelas) if parcelas.isdigit() else 1,
            data_pagamento=date.today(),
        )
        db.session.add(p)

        saldo_restante = saldo_antes - valor
        if c.status == 'fechada':
            # Comanda já fechada (ex: esta mesma baixa está completando um
            # pagamento parcial anterior) — reconcilia o saldo transferido
            # à cliente com o que sobra agora, não só quando zera.
            _reconciliar_saldo_ajustado(c, saldo_restante)
            _sync_conta_receber(c)
        elif saldo_restante <= 0:
            # Auto-fechar e transferir saldo residual para conta do cliente
            _fechar_comanda(c, saldo_override=saldo_restante)

        db.session.commit()
        flash('Pagamento registrado.', 'success')
    except Exception as exc:
        db.session.rollback()
        flash(f'Erro ao registrar pagamento: {exc}', 'error')
    return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))


@admin_bp.route('/financeiro/comandas/<int:comanda_id>/pagamento/<int:pag_id>/excluir', methods=['POST'])
@login_required
def comanda_pagamento_excluir(comanda_id, pag_id):
    from decimal import Decimal
    p = db.get_or_404(PagamentoComanda, pag_id)
    c = db.get_or_404(Comanda, comanda_id)
    if not financeiro_pode_acessar(c):
        abort(403, description=_financeiro_mensagem_bloqueio())

    # Reverter fechamento (desfaz ajuste de saldo do cliente)
    if c.status == 'fechada':
        _reabrir_comanda(c)

    # Devolver ao saldo do cliente se era pagamento via saldo
    if p.forma_pagamento == 'saldo_cliente' and c.cliente_id:
        c.cliente.saldo = (c.cliente.saldo or Decimal('0')) + p.valor

    db.session.delete(p)
    db.session.commit()
    flash('Pagamento removido.', 'success')
    return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))


@admin_bp.route('/financeiro/comandas/<int:comanda_id>/fechar', methods=['POST'])
@login_required
def comanda_fechar(comanda_id):
    c = db.get_or_404(Comanda, comanda_id)
    if not financeiro_pode_acessar(c):
        abort(403, description=_financeiro_mensagem_bloqueio())
    if c.saldo > 0 and not c.cliente_id:
        flash('Esta comanda ficaria com saldo devedor, mas não está vinculada a nenhum cliente '
              'cadastrado. Vincule um cliente antes de fechar, para a dívida poder ser cobrada depois.', 'error')
        return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
    _fechar_comanda(c)
    db.session.commit()
    flash('Comanda fechada.', 'success')
    return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))


@admin_bp.route('/financeiro/comandas/<int:comanda_id>/excluir', methods=['POST'])
@login_required
def comanda_excluir(comanda_id):
    if not is_administrador():
        flash('Apenas administradores podem excluir comandas.', 'error')
        return redirect(url_for('admin.comanda_detalhe', comanda_id=comanda_id))
    c = db.get_or_404(Comanda, comanda_id)

    # Reverter efeitos no saldo do cliente antes de excluir
    if c.cliente_id:
        from decimal import Decimal
        cl = c.cliente
        if cl:
            # Reverter saldo_ajustado (transferido ao fechar a comanda)
            if c.saldo_ajustado is not None:
                cl.saldo = (cl.saldo or Decimal('0')) + c.saldo_ajustado
            # Reembolsar pagamentos feitos com saldo do cliente
            for p in c.pagamentos:
                if p.forma_pagamento == 'saldo_cliente':
                    cl.saldo = (cl.saldo or Decimal('0')) + p.valor

    # Desfaz o cashback desta comanda (apaga o que ela gerou, devolve o que
    # ela consumiu do saldo da cliente) — precisa rodar antes de excluir,
    # já que CashbackCliente referencia esta comanda.
    _reverter_cashback(c)

    # Se a comanda é de venda de pacote, exclui a venda e desvincula as sessões
    venda = getattr(c, 'venda_pacote', None)
    if venda:
        for item in list(venda.itens):
            # Desvincula agendamentos que referenciam esta sessão do pacote
            for ag in list(item.agendamentos_sessao):
                ag.venda_pacote_item_id = None
            # Desvincula comanda_itens que referenciam esta sessão
            for ci in list(item.comanda_usos):
                ci.venda_pacote_item_id = None
        db.session.flush()
        db.session.delete(venda)
        db.session.flush()

    # Desvincula o agendamento antes de excluir (agendamento NÃO é excluído)
    c.agendamento_id = None
    db.session.flush()
    db.session.delete(c)
    db.session.commit()

    if venda:
        flash('Comanda e venda de pacote vinculada excluídas.', 'success')
    else:
        flash('Comanda excluída. O agendamento vinculado foi mantido.', 'success')
    return redirect(url_for('admin.financeiro_comandas'))


# ── Categorias Financeiras (Contas a Pagar/Receber) ───────────────────────────

@admin_bp.route('/financeiro/categorias', methods=['GET', 'POST'])
@login_required
def financeiro_categorias():
    if request.method == 'POST':
        action  = request.form.get('action')
        cat_id  = request.form.get('id', '')
        nome    = request.form.get('nome', '').strip()
        descr   = request.form.get('descricao', '').strip() or None

        if action == 'save':
            if not nome:
                flash('Nome é obrigatório.', 'error')
            elif cat_id:
                c = db.get_or_404(CategoriaFinanceira, int(cat_id))
                c.nome, c.descricao = nome, descr
                db.session.commit()
                flash('Categoria atualizada.', 'success')
            else:
                db.session.add(CategoriaFinanceira(nome=nome, descricao=descr))
                db.session.commit()
                flash('Categoria criada.', 'success')

        elif action == 'delete' and cat_id:
            c = db.get_or_404(CategoriaFinanceira, int(cat_id))
            em_uso = (tq(ContaPagar).filter_by(categoria_id=c.id).first()
                      or tq(ContaReceber).filter_by(categoria_id=c.id).first())
            if em_uso:
                flash('Categoria está em uso e não pode ser excluída.', 'error')
            else:
                db.session.delete(c)
                db.session.commit()
                flash('Categoria excluída.', 'success')

        elif action == 'toggle' and cat_id:
            c = db.get_or_404(CategoriaFinanceira, int(cat_id))
            c.ativo = not c.ativo
            db.session.commit()

        return redirect(url_for('admin.financeiro_categorias'))

    all_cats = tq(CategoriaFinanceira).order_by(CategoriaFinanceira.nome).all()
    return render_template('admin/financeiro_categorias.html', categorias=all_cats)


# ── Contas a Pagar ────────────────────────────────────────────────────────────

_CONTAS_PER_PAGE_OPTIONS = [25, 50, 100, 200, 500]


def _contas_pagar_redirect():
    """Redireciona de volta pra listagem preservando os filtros/paginação que
    o formulário de ação (editar/baixa/excluir) recebeu como campos ocultos —
    sem isso, toda ação zerava o filtro que o usuário tinha aplicado."""
    args = {}
    for key in ('status', 'dt_ini', 'dt_fim', 'unidade', 'per_page', 'page'):
        val = request.form.get(key, '').strip()
        if val:
            args[key] = val
    return redirect(url_for('admin.contas_pagar', **args))


def _contas_per_page_e_pagina():
    try:
        per_page = int(request.args.get('per_page', 50))
    except (ValueError, TypeError):
        per_page = 50
    if per_page not in _CONTAS_PER_PAGE_OPTIONS:
        per_page = 50
    try:
        page = max(1, int(request.args.get('page', 1)))
    except (ValueError, TypeError):
        page = 1
    return per_page, page


@admin_bp.route('/financeiro/contas-a-pagar', methods=['GET', 'POST'])
@login_required
def contas_pagar():
    from datetime import date as _date
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'nova':
            desc     = request.form.get('descricao', '').strip()
            valor_s  = _parse_valor_br(request.form.get('valor', ''))
            venc_s   = request.form.get('vencimento', '').strip()
            cat_id_s = request.form.get('categoria_id', '').strip()
            uni_id_s = request.form.get('unidade_id', '').strip()
            forn     = request.form.get('fornecedor', '').strip() or None
            obs      = request.form.get('observacoes', '').strip() or None
            if not desc or not valor_s or not venc_s:
                flash('Preencha descrição, valor e vencimento.', 'error')
            else:
                try:
                    from decimal import Decimal
                    db.session.add(ContaPagar(
                        descricao=desc, valor=Decimal(valor_s),
                        vencimento=_date.fromisoformat(venc_s),
                        categoria_id=int(cat_id_s) if cat_id_s else None,
                        unidade_id=int(uni_id_s) if uni_id_s else None,
                        fornecedor=forn, observacoes=obs,
                    ))
                    db.session.commit()
                    flash('Conta a pagar criada.', 'success')
                except Exception:
                    db.session.rollback()
                    flash('Dados inválidos.', 'error')
        return redirect(url_for('admin.contas_pagar'))

    status_f  = request.args.get('status', '')
    dt_ini_s  = request.args.get('dt_ini', '')
    dt_fim_s  = request.args.get('dt_fim', '')
    unidade_f = request.args.get('unidade', '')
    q = tq(ContaPagar)
    if status_f:
        q = q.filter_by(status=status_f)
    if unidade_f:
        try:
            q = q.filter_by(unidade_id=int(unidade_f))
        except ValueError:
            pass
    if dt_ini_s:
        try:
            q = q.filter(ContaPagar.vencimento >= _date.fromisoformat(dt_ini_s))
        except ValueError:
            pass
    if dt_fim_s:
        try:
            q = q.filter(ContaPagar.vencimento <= _date.fromisoformat(dt_fim_s))
        except ValueError:
            pass
    q = q.order_by(ContaPagar.vencimento.asc())
    contas_todas   = q.all()
    total_pendente = sum(cp.valor for cp in contas_todas if cp.status == 'pendente')
    total_pago     = sum(cp.valor for cp in contas_todas if cp.status == 'pago')
    per_page, page = _contas_per_page_e_pagina()
    pagination     = q.paginate(page=page, per_page=per_page, error_out=False)
    categorias_fin = tq(CategoriaFinanceira).filter_by(ativo=True).order_by(CategoriaFinanceira.nome).all()
    unidades_list  = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()
    return render_template('admin/contas_pagar.html', contas=pagination.items, pagination=pagination,
                           status_f=status_f, dt_ini=dt_ini_s, dt_fim=dt_fim_s, unidade_f=unidade_f,
                           formas=FORMA_PAGAMENTO, hoje=_date.today().isoformat(),
                           total_pendente=total_pendente, total_pago=total_pago,
                           per_page=per_page, per_page_options=_CONTAS_PER_PAGE_OPTIONS,
                           categorias_fin=categorias_fin, unidades_list=unidades_list)


@admin_bp.route('/financeiro/contas-a-pagar/<int:conta_id>/editar', methods=['POST'])
@login_required
def conta_pagar_editar(conta_id):
    from datetime import date as _date
    cp = tq(ContaPagar).filter_by(id=conta_id).first_or_404()
    desc     = request.form.get('descricao', '').strip()
    valor_s  = _parse_valor_br(request.form.get('valor', ''))
    venc_s   = request.form.get('vencimento', '').strip()
    cat_id_s = request.form.get('categoria_id', '').strip()
    uni_id_s = request.form.get('unidade_id', '').strip()
    forn     = request.form.get('fornecedor', '').strip() or None
    obs      = request.form.get('observacoes', '').strip() or None
    if not desc or not valor_s or not venc_s:
        flash('Preencha descrição, valor e vencimento.', 'error')
    else:
        try:
            from decimal import Decimal
            cp.descricao     = desc
            cp.valor          = Decimal(valor_s)
            cp.vencimento     = _date.fromisoformat(venc_s)
            cp.categoria_id   = int(cat_id_s) if cat_id_s else None
            cp.unidade_id     = int(uni_id_s) if uni_id_s else None
            cp.fornecedor     = forn
            cp.observacoes    = obs
            db.session.commit()
            flash('Conta a pagar atualizada.', 'success')
        except Exception:
            db.session.rollback()
            flash('Dados inválidos.', 'error')
    return _contas_pagar_redirect()


@admin_bp.route('/financeiro/contas-a-pagar/<int:conta_id>', methods=['GET'])
@login_required
def conta_pagar_detalhe(conta_id):
    cp = tq(ContaPagar).filter_by(id=conta_id).first_or_404()
    forma_label = dict(FORMA_PAGAMENTO).get(cp.forma_pagamento, cp.forma_pagamento)
    return render_template('admin/conta_pagar_detalhe.html', cp=cp, forma_label=forma_label)


@admin_bp.route('/financeiro/contas-a-pagar/<int:conta_id>/pagar', methods=['POST'])
@login_required
def conta_pagar_baixa(conta_id):
    from datetime import date as _date
    cp = db.get_or_404(ContaPagar, conta_id)
    forma   = request.form.get('forma_pagamento', '').strip()
    data_s  = request.form.get('data_pagamento', _date.today().isoformat()).strip()
    if not forma:
        flash('Selecione a forma de pagamento.', 'error')
        return _contas_pagar_redirect()
    try:
        cp.data_pagamento  = _date.fromisoformat(data_s)
    except ValueError:
        cp.data_pagamento  = _date.today()
    cp.status          = 'pago'
    cp.forma_pagamento = forma
    db.session.commit()
    flash('Pagamento registrado.', 'success')
    return _contas_pagar_redirect()


@admin_bp.route('/financeiro/contas-a-pagar/<int:conta_id>/excluir', methods=['POST'])
@login_required
def conta_pagar_excluir(conta_id):
    cp = db.get_or_404(ContaPagar, conta_id)
    db.session.delete(cp)
    db.session.commit()
    flash('Conta excluída.', 'success')
    return _contas_pagar_redirect()


# ── Contas a Receber ──────────────────────────────────────────────────────────

@admin_bp.route('/financeiro/contas-a-receber', methods=['GET', 'POST'])
@login_required
def contas_receber():
    from datetime import date as _date
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'nova':
            desc      = request.form.get('descricao', '').strip()
            valor_s   = _parse_valor_br(request.form.get('valor', ''))
            venc_s    = request.form.get('vencimento', '').strip()
            cli_s     = request.form.get('cliente_id', '').strip()
            cat_id_s  = request.form.get('categoria_id', '').strip()
            uni_id_s  = request.form.get('unidade_id', '').strip()
            obs       = request.form.get('observacoes', '').strip() or None
            if not desc or not valor_s or not venc_s:
                flash('Preencha descrição, valor e vencimento.', 'error')
            else:
                try:
                    from decimal import Decimal
                    db.session.add(ContaReceber(
                        descricao=desc, valor=Decimal(valor_s),
                        vencimento=_date.fromisoformat(venc_s),
                        cliente_id=int(cli_s) if cli_s else None,
                        categoria_id=int(cat_id_s) if cat_id_s else None,
                        unidade_id=int(uni_id_s) if uni_id_s else None,
                        observacoes=obs,
                    ))
                    db.session.commit()
                    flash('Conta a receber criada.', 'success')
                except Exception:
                    db.session.rollback()
                    flash('Dados inválidos.', 'error')
        return redirect(url_for('admin.contas_receber'))

    status_f  = request.args.get('status', '')
    dt_ini_s  = request.args.get('dt_ini', '')
    dt_fim_s  = request.args.get('dt_fim', '')
    unidade_f = request.args.get('unidade', '')
    q = tq(ContaReceber)
    if status_f:
        q = q.filter_by(status=status_f)
    if unidade_f:
        try:
            q = q.filter_by(unidade_id=int(unidade_f))
        except ValueError:
            pass
    if dt_ini_s:
        try:
            q = q.filter(ContaReceber.vencimento >= _date.fromisoformat(dt_ini_s))
        except ValueError:
            pass
    if dt_fim_s:
        try:
            q = q.filter(ContaReceber.vencimento <= _date.fromisoformat(dt_fim_s))
        except ValueError:
            pass
    q = q.order_by(ContaReceber.vencimento.asc())
    contas_todas    = q.all()
    total_pendente  = sum(cr.valor for cr in contas_todas if cr.status == 'pendente')
    total_recebido  = sum(cr.valor for cr in contas_todas if cr.status == 'recebido')
    per_page, page  = _contas_per_page_e_pagina()
    pagination      = q.paginate(page=page, per_page=per_page, error_out=False)
    clientes_list   = tq(Cliente).order_by(Cliente.nome).all()
    categorias_fin  = tq(CategoriaFinanceira).filter_by(ativo=True).order_by(CategoriaFinanceira.nome).all()
    unidades_list   = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()
    return render_template('admin/contas_receber.html', contas=pagination.items, pagination=pagination,
                           status_f=status_f, dt_ini=dt_ini_s, dt_fim=dt_fim_s, unidade_f=unidade_f,
                           formas=FORMA_PAGAMENTO, hoje=_date.today().isoformat(),
                           total_pendente=total_pendente, total_recebido=total_recebido,
                           per_page=per_page, per_page_options=_CONTAS_PER_PAGE_OPTIONS,
                           clientes_list=clientes_list, categorias_fin=categorias_fin, unidades_list=unidades_list)


@admin_bp.route('/financeiro/contas-a-receber/<int:conta_id>/editar', methods=['POST'])
@login_required
def conta_receber_editar(conta_id):
    from datetime import date as _date
    cr = tq(ContaReceber).filter_by(id=conta_id).first_or_404()
    if cr.comanda_id:
        flash('Contas geradas automaticamente a partir de uma comanda não podem ser editadas aqui.', 'error')
        return redirect(url_for('admin.contas_receber'))
    desc     = request.form.get('descricao', '').strip()
    valor_s  = _parse_valor_br(request.form.get('valor', ''))
    venc_s   = request.form.get('vencimento', '').strip()
    cli_s    = request.form.get('cliente_id', '').strip()
    cat_id_s = request.form.get('categoria_id', '').strip()
    uni_id_s = request.form.get('unidade_id', '').strip()
    obs      = request.form.get('observacoes', '').strip() or None
    if not desc or not valor_s or not venc_s:
        flash('Preencha descrição, valor e vencimento.', 'error')
    else:
        try:
            from decimal import Decimal
            cr.descricao    = desc
            cr.valor         = Decimal(valor_s)
            cr.vencimento    = _date.fromisoformat(venc_s)
            cr.cliente_id    = int(cli_s) if cli_s else None
            cr.categoria_id  = int(cat_id_s) if cat_id_s else None
            cr.unidade_id    = int(uni_id_s) if uni_id_s else None
            cr.observacoes   = obs
            db.session.commit()
            flash('Conta a receber atualizada.', 'success')
        except Exception:
            db.session.rollback()
            flash('Dados inválidos.', 'error')
    return redirect(url_for('admin.contas_receber'))


@admin_bp.route('/financeiro/contas-a-receber/<int:conta_id>/receber', methods=['POST'])
@login_required
def conta_receber_baixa(conta_id):
    from datetime import date as _date
    cr = db.get_or_404(ContaReceber, conta_id)
    forma  = request.form.get('forma_pagamento', '').strip()
    data_s = request.form.get('data_recebimento', _date.today().isoformat()).strip()
    if not forma:
        flash('Selecione a forma de pagamento.', 'error')
        return redirect(url_for('admin.contas_receber'))
    try:
        data_rec = _date.fromisoformat(data_s)
    except ValueError:
        data_rec = _date.today()

    cr.status          = 'recebido'
    cr.forma_pagamento = forma
    cr.data_recebimento = data_rec

    # If linked to a comanda, add payment and reconcile saldo
    if cr.comanda_id:
        comanda = db.session.get(Comanda, cr.comanda_id)
        if comanda:
            db.session.add(PagamentoComanda(
                comanda_id=comanda.id, forma_pagamento=forma,
                valor=cr.valor, parcelas=1, data_pagamento=data_rec,
            ))
            db.session.flush()  # garante que comanda.saldo já reflita o pagamento acima
            if comanda.status == 'fechada':
                _reconciliar_saldo_ajustado(comanda, comanda.saldo)
                _sync_conta_receber(comanda)

    db.session.commit()
    flash('Recebimento registrado com sucesso.', 'success')
    return redirect(url_for('admin.contas_receber'))


@admin_bp.route('/financeiro/contas-a-receber/<int:conta_id>/excluir', methods=['POST'])
@login_required
def conta_receber_excluir(conta_id):
    cr = db.get_or_404(ContaReceber, conta_id)
    db.session.delete(cr)
    db.session.commit()
    flash('Conta excluída.', 'success')
    return redirect(url_for('admin.contas_receber'))


# ── Onboarding / Boas-vindas ──────────────────────────────────────────────────

def _checklist_estado(empresa_id):
    """Retorna dict com o estado de cada item do checklist de configuração."""
    import os
    return {
        'profissionais': Profissional.query.filter_by(empresa_id=empresa_id, ativo=True).count() > 0,
        'expediente':    Expediente.query.filter_by(empresa_id=empresa_id).count() > 0,
        'servicos':      Servico.query.filter_by(empresa_id=empresa_id, ativo=True).count() > 0,
        'whatsapp':      bool(os.getenv('WHATSAPP_PHONE_NUMBER_ID')),
    }


@admin_bp.route('/boas-vindas')
@login_required
def boas_vindas():
    eid = g.get('empresa_id')
    checklist = _checklist_estado(eid) if eid else {}
    total     = len(checklist)
    feitos    = sum(checklist.values())
    return render_template('admin/boas_vindas.html',
                           checklist=checklist, feitos=feitos, total=total)


# ── Formas de Pagamento ────────────────────────────────────────────────────────

@admin_bp.route('/financeiro/formas-pagamento', methods=['GET', 'POST'])
@login_required
def formas_pagamento():
    from decimal import Decimal, InvalidOperation

    if request.method == 'POST':
        action    = request.form.get('action')
        forma_id  = request.form.get('id', '')

        def _dec(field, default='0'):
            try:
                return Decimal(_parse_valor_br(request.form.get(field, default), default))
            except (InvalidOperation, AttributeError):
                return Decimal(default)

        def _int(field, default=0):
            try:
                return int(request.form.get(field, default))
            except (ValueError, TypeError):
                return default

        if action == 'save':
            codigo = request.form.get('codigo', '').strip()
            if not codigo or codigo not in dict(FORMA_PAGAMENTO):
                flash('Selecione uma forma de pagamento válida.', 'error')
                return redirect(url_for('admin.formas_pagamento'))

            dup = tq(FormaPagamento).filter(FormaPagamento.codigo == codigo)
            if forma_id:
                dup = dup.filter(FormaPagamento.id != int(forma_id))
            if dup.first():
                flash('Já existe uma configuração cadastrada para essa forma de pagamento.', 'error')
                return redirect(url_for('admin.formas_pagamento'))

            f = db.get_or_404(FormaPagamento, int(forma_id)) if forma_id else FormaPagamento()
            f.codigo               = codigo
            f.observacao           = request.form.get('observacao', '').strip() or None
            f.taxa_administracao   = _dec('taxa_administracao')
            f.taxa_fixa            = _dec('taxa_fixa')
            f.impostos             = _dec('impostos')
            f.juros_antecipacao    = _dec('juros_antecipacao')
            f.prazo_liberacao      = _int('prazo_liberacao', 0)
            f.permite_parcelamento = bool(request.form.get('permite_parcelamento'))
            f.max_parcelas         = _int('max_parcelas', 1)
            f.liberacao_automatica = bool(request.form.get('liberacao_automatica'))
            f.descontar_taxas      = bool(request.form.get('descontar_taxas'))
            f.controle_caixa       = bool(request.form.get('controle_caixa'))
            f.ativo                = bool(request.form.get('ativo'))
            f.updated_at           = datetime.utcnow()
            if not forma_id:
                db.session.add(f)
            db.session.commit()
            flash('Forma de pagamento salva.', 'success')

        elif action == 'delete' and forma_id:
            f = db.get_or_404(FormaPagamento, int(forma_id))
            db.session.delete(f)
            db.session.commit()
            flash('Forma de pagamento excluída.', 'success')

        elif action == 'toggle' and forma_id:
            f = db.get_or_404(FormaPagamento, int(forma_id))
            f.ativo = not f.ativo
            db.session.commit()

        return redirect(url_for('admin.formas_pagamento'))

    formas = tq(FormaPagamento).all()
    formas.sort(key=lambda f: f.nome)
    return render_template('admin/formas_pagamento.html', formas=formas, opcoes=FORMA_PAGAMENTO)


# ── Comissões ─────────────────────────────────────────────────────────────────

@admin_bp.route('/financeiro/comissoes', methods=['GET', 'POST'])
@login_required
def comissoes():
    from datetime import date as _date, timedelta
    import calendar as _cal
    from decimal import Decimal

    scope = comissoes_scope()
    if scope == 'none':
        abort(403)

    if request.method == 'POST':
        action = request.form.get('action', '')
        if action in ('pagar', 'pagar_um'):
            if scope != 'all':
                abort(403)
            ids  = request.form.getlist('item_ids') if action == 'pagar' else [request.form.get('item_id')]
            forma = request.form.get('forma_pagamento', 'dinheiro')
            data_s = request.form.get('data_pagamento', _date.today().isoformat())
            try:
                data_pag = _date.fromisoformat(data_s)
            except ValueError:
                data_pag = _date.today()
            for id_s in ids:
                if not id_s:
                    continue
                try:
                    item = db.session.get(ComandaItem, int(id_s))
                    if item:
                        item.comissao_paga      = True
                        item.comissao_data_pag  = data_pag
                        item.comissao_forma_pag = forma
                except Exception:
                    pass
            db.session.commit()
            flash('Comissões registradas como pagas.', 'success')
        return redirect(url_for('admin.comissoes',
                                periodo=request.args.get('periodo', 'mes'),
                                profissional_id=request.args.get('profissional_id', ''),
                                status=request.args.get('status', '')))

    # ── Filtros ──
    hoje      = _date.today()
    periodo   = request.args.get('periodo', 'mes')
    dt_ini_s  = request.args.get('dt_ini', '')
    dt_fim_s  = request.args.get('dt_fim', '')
    prof_id_s = request.args.get('profissional_id', '')
    status_f  = request.args.get('status', '')
    if scope == 'own':
        prof = current_profissional()
        prof_id_s = str(prof.id) if prof else '-1'

    if periodo == 'hoje':
        dt_ini = dt_fim = hoje
    elif periodo == 'semana':
        dt_ini = hoje - timedelta(days=hoje.weekday())
        dt_fim = dt_ini + timedelta(days=6)
    elif periodo == 'custom':
        try:
            dt_ini = _date.fromisoformat(dt_ini_s) if dt_ini_s else hoje.replace(day=1)
        except ValueError:
            dt_ini = hoje.replace(day=1)
        try:
            dt_fim = _date.fromisoformat(dt_fim_s) if dt_fim_s else hoje
        except ValueError:
            dt_fim = hoje
    else:  # mes
        dt_ini = hoje.replace(day=1)
        dt_fim = hoje.replace(day=_cal.monthrange(hoje.year, hoje.month)[1])

    _eid_c = g.get('empresa_id')
    q = (tq(ComandaItem)
         .join(Comanda, Comanda.id == ComandaItem.comanda_id)
         .filter(
             Comanda.status == 'fechada',
             Comanda.data >= dt_ini,
             Comanda.data <= dt_fim,
             ComandaItem.comissao_valor.isnot(None),
             ComandaItem.comissao_valor != 0,
             *((Comanda.empresa_id == _eid_c,) if _eid_c else ()),
         ))

    if prof_id_s:
        try:
            q = q.filter(ComandaItem.profissional_id == int(prof_id_s))
        except ValueError:
            pass

    if status_f == 'pendente':
        q = q.filter(db.or_(ComandaItem.comissao_paga.is_(None),
                             ComandaItem.comissao_paga == False))
    elif status_f == 'pago':
        q = q.filter(ComandaItem.comissao_paga == True)

    items = q.order_by(Comanda.data.desc()).all()

    total_com      = sum(i.comissao_calculada for i in items) or Decimal('0')
    total_pago_com = sum(i.comissao_calculada for i in items if i.comissao_paga) or Decimal('0')
    total_pend     = total_com - total_pago_com
    total_servico  = sum(i.valor * i.quantidade for i in items) or Decimal('0')

    profs = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()

    return render_template('admin/comissoes.html',
        items=items, profs=profs, formas=FORMA_PAGAMENTO,
        periodo=periodo, dt_ini=dt_ini.isoformat(), dt_fim=dt_fim.isoformat(),
        dt_ini_s=dt_ini_s, dt_fim_s=dt_fim_s,
        prof_id=prof_id_s, status_f=status_f,
        hoje=hoje.isoformat(),
        total_com=total_com, total_pago_com=total_pago_com, total_pend=total_pend,
        total_servico=total_servico)


@admin_bp.route('/relatorios/comissoes')
@login_required
def relatorio_comissoes():
    from datetime import date as _date
    import calendar as _cal
    from decimal import Decimal

    scope = comissoes_scope()
    if scope == 'none':
        abort(403)

    hoje = _date.today()
    dt_ini_s     = request.args.get('dt_ini', '')
    dt_fim_s     = request.args.get('dt_fim', '')
    unidade_id_s = request.args.get('unidade_id', '')
    prof_id_s    = request.args.get('profissional_id', '')

    try:
        dt_ini = _date.fromisoformat(dt_ini_s) if dt_ini_s else hoje.replace(day=1)
    except ValueError:
        dt_ini = hoje.replace(day=1)
    try:
        dt_fim = _date.fromisoformat(dt_fim_s) if dt_fim_s else hoje.replace(day=_cal.monthrange(hoje.year, hoje.month)[1])
    except ValueError:
        dt_fim = hoje.replace(day=_cal.monthrange(hoje.year, hoje.month)[1])

    unidade_id = int(unidade_id_s) if unidade_id_s.isdigit() else None
    prof_id    = int(prof_id_s) if (prof_id_s.isdigit() and unidade_id) else None
    if scope == 'own':
        prof = current_profissional()
        prof_id = prof.id if prof else -1

    _eid_c = g.get('empresa_id')

    def _base_query():
        return (tq(ComandaItem)
                .join(Comanda, Comanda.id == ComandaItem.comanda_id)
                .filter(
                    Comanda.status == 'fechada',
                    Comanda.data >= dt_ini,
                    Comanda.data <= dt_fim,
                    ComandaItem.comissao_valor.isnot(None),
                    ComandaItem.comissao_valor != 0,
                    *((Comanda.empresa_id == _eid_c,) if _eid_c else ()),
                ))

    q = _base_query()
    if unidade_id:
        q = q.filter(Comanda.unidade_id == unidade_id)
    if prof_id:
        q = q.filter(ComandaItem.profissional_id == prof_id)
    items = q.all()

    profissionais_disponiveis = []
    if unidade_id:
        profissionais_disponiveis = (tq(Profissional)
                                     .filter_by(unidade_id=unidade_id, ativo=True)
                                     .order_by(Profissional.nome).all())

    unidades = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()

    # ── Agregação: unidade -> profissional -> serviço ──
    def _novo_leaf():
        return {'nome': '', 'quantidade': 0, 'valor_total_servico': Decimal('0'),
                'valor_total_comissao': Decimal('0'), 'comissao_paga': Decimal('0'),
                'comissao_pendente': Decimal('0'), 'tipos': set()}

    grupos = defaultdict(lambda: defaultdict(lambda: defaultdict(_novo_leaf)))
    unidade_nomes = {}
    profissional_nomes = {}

    for item in items:
        u_id = item.comanda.unidade_id
        p_id = item.profissional_id
        s_key = item.servico_id if item.servico_id else ('desc', item.descricao)
        nome_servico = item.servico.nome if item.servico else item.descricao

        unidade_nomes.setdefault(u_id, item.comanda.unidade.label() if item.comanda.unidade else 'Sem unidade')
        profissional_nomes.setdefault(p_id, item.profissional.nome if item.profissional else 'Sem profissional')

        leaf = grupos[u_id][p_id][s_key]
        leaf['nome'] = nome_servico
        leaf['quantidade'] += item.quantidade or 1
        leaf['valor_total_servico'] += (item.valor or 0) * (item.quantidade or 1)
        comissao = item.comissao_calculada
        leaf['valor_total_comissao'] += comissao
        if item.comissao_paga:
            leaf['comissao_paga'] += comissao
        else:
            leaf['comissao_pendente'] += comissao
        leaf['tipos'].add((item.comissao_tipo, item.comissao_valor))

    def _pct_label(tipos, valor_total_servico, valor_total_comissao):
        tipos_grupo = {t for t, _ in tipos}
        if tipos_grupo == {'R'}:
            return 'R$ fixo'
        if tipos_grupo == {'%'}:
            if len(tipos) == 1:
                (_, v), = tipos
                return f"{v:.2f}".replace('.', ',') + '%'
            if valor_total_servico:
                pct = (valor_total_comissao / valor_total_servico) * 100
                return f"{pct:.2f}".replace('.', ',') + '%'
            return '—'
        return 'misto'

    def _somar(filhos):
        out = {'valor_total_servico': Decimal('0'), 'valor_total_comissao': Decimal('0'),
               'comissao_paga': Decimal('0'), 'comissao_pendente': Decimal('0')}
        for f in filhos:
            out['valor_total_servico']  += f['valor_total_servico']
            out['valor_total_comissao'] += f['valor_total_comissao']
            out['comissao_paga']        += f['comissao_paga']
            out['comissao_pendente']    += f['comissao_pendente']
        return out

    relatorio = []
    for u_id in sorted(grupos.keys(), key=lambda k: unidade_nomes[k].lower()):
        profissionais = []
        for p_id in sorted(grupos[u_id].keys(), key=lambda k: profissional_nomes[k].lower()):
            servicos = []
            for s_key in sorted(grupos[u_id][p_id].keys(), key=lambda k: grupos[u_id][p_id][k]['nome'].lower()):
                s = grupos[u_id][p_id][s_key]
                servicos.append({
                    'nome': s['nome'],
                    'valor_unitario': (s['valor_total_servico'] / s['quantidade']) if s['quantidade'] else Decimal('0'),
                    'pct_label': _pct_label(s['tipos'], s['valor_total_servico'], s['valor_total_comissao']),
                    'valor_total_servico': s['valor_total_servico'],
                    'valor_total_comissao': s['valor_total_comissao'],
                    'comissao_paga': s['comissao_paga'],
                    'comissao_pendente': s['comissao_pendente'],
                })
            subtotal_prof = _somar(servicos)
            profissionais.append({'id': p_id, 'nome': profissional_nomes[p_id],
                                  'servicos': servicos, 'subtotal': subtotal_prof})
        subtotal_unidade = _somar([p['subtotal'] for p in profissionais])
        relatorio.append({'id': u_id, 'nome': unidade_nomes[u_id],
                          'profissionais': profissionais, 'subtotal': subtotal_unidade})

    total_geral = _somar([u['subtotal'] for u in relatorio])

    return render_template('admin/relatorio_comissoes.html',
        relatorio=relatorio, total_geral=total_geral,
        unidades=unidades, profissionais_disponiveis=profissionais_disponiveis,
        unidade_id=unidade_id, prof_id=prof_id,
        dt_ini=dt_ini.isoformat(), dt_fim=dt_fim.isoformat())


@admin_bp.route('/relatorios/assistente')
@login_required
def relatorios_assistente():
    """Assistente de Relatórios por IA — chat em linguagem natural sobre
    agendamentos/faturamento (ver admin/relatorios_ia.py). Restrito a
    administrador via _ADMIN_ONLY_ENDPOINTS (admin/__init__.py) e aos planos
    Avançado/Profissional (mesmo critério de tem_agendamento_online/
    tem_atendimento_ia, ver admin.atendimento_ia)."""
    if not g.empresa.tem_assistente_relatorios_ia():
        abort(404)
    return render_template('admin/relatorios_assistente.html')


@admin_bp.route('/relatorios/assistente/perguntar', methods=['POST'])
@login_required
def relatorios_assistente_perguntar():
    if not g.empresa.tem_assistente_relatorios_ia():
        abort(404)
    payload = request.get_json(silent=True) or {}
    pergunta = (payload.get('pergunta') or '').strip()
    if not pergunta:
        return jsonify({'erro': 'Digite uma pergunta.'}), 400
    historico = payload.get('historico') or []

    try:
        resultado = relatorios_ia.responder_pergunta(pergunta, historico, g.empresa, g.empresa_id)
    except relatorios_ia.RelatorioIAError as e:
        current_app.logger.warning('Assistente de relatórios falhou: %s', e)
        return jsonify({'erro': 'Não consegui consultar agora. Tente novamente em alguns instantes.'}), 503

    return jsonify({'resposta': resultado['resposta'], 'dados': resultado['ultimo_resultado']})


@admin_bp.route('/campanhas')
@login_required
def campanhas():
    from datetime import date as _date, timedelta
    from decimal import Decimal
    from sqlalchemy import func

    hoje = _date.today()
    dt_ini_s = request.args.get('dt_ini', '')
    dt_fim_s = request.args.get('dt_fim', '')

    try:
        dt_ini = _date.fromisoformat(dt_ini_s) if dt_ini_s else hoje.replace(day=1)
    except ValueError:
        dt_ini = hoje.replace(day=1)
    try:
        dt_fim = _date.fromisoformat(dt_fim_s) if dt_fim_s else hoje
    except ValueError:
        dt_fim = hoje

    anuncios = tq(AnuncioMeta).all()
    anuncio_por_ad_id = {a.ad_id: a for a in anuncios}

    gasto_por_anuncio = dict(db.session.query(
        InsightDiarioAnuncio.anuncio_id, func.sum(InsightDiarioAnuncio.gasto)
    ).filter(
        InsightDiarioAnuncio.anuncio_id.in_([a.id for a in anuncios] or [-1]),
        InsightDiarioAnuncio.data.between(dt_ini, dt_fim),
    ).group_by(InsightDiarioAnuncio.anuncio_id).all())

    leads_periodo = tq(Lead).filter(
        Lead.ad_id.isnot(None),
        Lead.created_at >= dt_ini, Lead.created_at < dt_fim + timedelta(days=1),
    ).all()

    por_campanha = {}

    def _linha(nome):
        return por_campanha.setdefault(nome, {'gasto': Decimal('0'), 'leads': 0, 'convertidos': 0, 'receita': Decimal('0')})

    for anuncio in anuncios:
        gasto = gasto_por_anuncio.get(anuncio.id)
        if gasto:
            _linha(anuncio.campanha_nome or anuncio.nome or anuncio.ad_id)['gasto'] += gasto

    for lead in leads_periodo:
        anuncio = anuncio_por_ad_id.get(lead.ad_id)
        nome = (anuncio.campanha_nome or anuncio.nome) if anuncio else (lead.ad_title or 'Anúncio não sincronizado')
        linha = _linha(nome)
        linha['leads'] += 1
        if lead.status == 'convertido':
            linha['convertidos'] += 1
            digits = ''.join(ch for ch in (lead.phone or '') if ch.isdigit())
            if len(digits) >= 8:
                cliente = tq(Cliente).filter(Cliente.telefone.like(f'%{digits[-8:]}')).first()
                if cliente:
                    # receita vitalícia do cliente (todas as comandas, não só do período) —
                    # decisão confirmada: reflete melhor o retorno real pro negócio de salão
                    linha['receita'] += sum(
                        (p.valor for cmd in cliente.comandas for p in cmd.pagamentos), Decimal('0'))

    linhas = []
    for nome, d in por_campanha.items():
        d['campanha'] = nome
        d['custo_lead'] = (d['gasto'] / d['leads']) if d['leads'] else None
        d['roas'] = (d['receita'] / d['gasto']) if d['gasto'] else None
        linhas.append(d)
    linhas.sort(key=lambda x: x['gasto'], reverse=True)

    return render_template('admin/campanhas.html', linhas=linhas,
                            dt_ini=dt_ini.isoformat(), dt_fim=dt_fim.isoformat(),
                            tem_conexao_ads=tq(IntegracaoMetaAds).filter_by(status='conectado').first() is not None)


# ── API JSON — modal de comanda na agenda ─────────────────────────────────────

def _comanda_to_json(c):
    return {
        'id': c.id,
        'codigo': c.codigo,
        'data': c.data.isoformat(),
        'nome_cliente': c.nome_cliente or '',
        'cliente_id': c.cliente_id,
        'cliente_saldo': float(c.cliente.saldo or 0) if c.cliente else 0,
        'cliente_nome': c.cliente.nome if c.cliente else '',
        'profissional_id': c.profissional_id,
        'profissional_nome': c.profissional.nome if c.profissional else '',
        'unidade_id': c.unidade_id,
        'desconto': float(c.desconto or 0),
        'observacoes': c.observacoes or '',
        'status': c.status,
        'valor_total': float(c.valor_total),
        'valor_pago': float(c.valor_pago),
        'saldo': float(c.saldo),
        'saldo_ajustado': float(c.saldo_ajustado) if c.saldo_ajustado is not None else None,
        'itens': [
            {'id': i.id, 'descricao': i.descricao, 'valor': float(i.valor),
             'quantidade': i.quantidade, 'servico_id': i.servico_id,
             'venda_pacote_item_id': i.venda_pacote_item_id,
             'profissional_id': i.profissional_id or '',
             'profissional_nome': i.profissional.nome if i.profissional else '',
             'comissao_valor': float(i.comissao_valor) if i.comissao_valor is not None else None,
             'comissao_tipo': i.comissao_tipo or '%'}
            for i in c.itens
        ],
        'pagamentos': [
            {'id': p.id, 'forma_pagamento': p.forma_pagamento,
             'forma_label': dict(FORMA_PAGAMENTO).get(p.forma_pagamento, p.forma_pagamento),
             'valor': float(p.valor), 'parcelas': p.parcelas or 1,
             'data_pagamento': p.data_pagamento.isoformat() if p.data_pagamento else None}
            for p in c.pagamentos
        ],
    }


@admin_bp.route('/api/ag/<int:ag_id>/comanda', methods=['POST'])
@login_required
def api_ag_comanda(ag_id):
    from datetime import date
    from decimal import Decimal
    a = db.get_or_404(Agendamento, ag_id)
    scope = financeiro_scope()
    if scope == 'none':
        return jsonify({'ok': False, 'error': _financeiro_mensagem_bloqueio()})
    if a.comanda:
        bloqueado = _financeiro_scope_bloqueado_json(a.comanda)
        if bloqueado:
            return bloqueado
        _sync_servicos_agendamento_comanda(a.comanda, a)
        return jsonify(_comanda_to_json(a.comanda))
    bloqueado = _financeiro_scope_bloqueado_json(a)
    if bloqueado:
        return bloqueado
    # Tenta auto-vincular cliente pelo telefone quando agendamento não tem cliente_id
    cliente_id = a.cliente_id
    if not cliente_id and a.telefone:
        digits = ''.join(ch for ch in a.telefone if ch.isdigit())
        if len(digits) >= 8:
            cl_match = tq(Cliente).filter(
                Cliente.telefone.like(f'%{digits[-8:]}')
            ).first()
            if cl_match:
                cliente_id = cl_match.id
                a.cliente_id = cl_match.id  # salva no agendamento também
    c = Comanda(
        codigo=_next_codigo(), data=a.data,
        cliente_id=cliente_id, nome_cliente=a.nome_cliente,
        agendamento_id=a.id, profissional_id=a.profissional_id,
        unidade_id=a.unidade_id, status='aberta',
    )
    db.session.add(c)
    db.session.flush()
    _add_servicos_agendamento_comanda(c, a)
    db.session.commit()
    return jsonify(_comanda_to_json(c))


@admin_bp.route('/api/comanda/<int:comanda_id>/pag-add', methods=['POST'])
@login_required
def api_comanda_pag_add(comanda_id):
    from datetime import date as _date
    from decimal import Decimal
    c = db.get_or_404(Comanda, comanda_id)
    bloqueado = _financeiro_scope_bloqueado_json(c)
    if bloqueado:
        return bloqueado
    pl = request.get_json(silent=True) or {}
    forma = pl.get('forma_pagamento', '').strip()
    try:
        valor = Decimal(_parse_valor_br(str(pl.get('valor', '0')), '0'))
    except Exception:
        return jsonify({'ok': False, 'error': 'Valor inválido.'})
    if not forma:
        return jsonify({'ok': False, 'error': 'Selecione a forma de pagamento.'})
    if valor <= 0:
        return jsonify({'ok': False, 'error': 'Valor deve ser positivo.'})
    saldo_antes = c.saldo
    if forma == 'saldo_cliente':
        if not c.cliente_id:
            return jsonify({'ok': False, 'error': 'Vincule um cliente à comanda antes de usar saldo.'})
        saldo_disp = c.cliente.saldo or Decimal('0')
        if saldo_disp <= 0:
            return jsonify({'ok': False, 'error': 'Cliente não possui crédito disponível.'})
        if valor > saldo_disp:
            return jsonify({'ok': False, 'error': f'Valor excede o crédito do cliente (R$ {saldo_disp:.2f}).'})
        c.cliente.saldo = saldo_disp - valor
    p = PagamentoComanda(
        comanda_id=c.id, forma_pagamento=forma, valor=valor,
        parcelas=int(pl.get('parcelas', 1) or 1), data_pagamento=_date.today(),
    )
    db.session.add(p)
    # Não fecha automaticamente uma comanda aberta: o fechamento (e a primeira
    # transferência de saldo/crédito ao cliente) só ocorre quando o usuário
    # salva explicitamente com status "fechada". Mas se a comanda JÁ estava
    # fechada, o saldo transferido à cliente precisa acompanhar esse novo
    # pagamento na hora — senão fica uma dívida/crédito obsoleto no saldo
    # dela mesmo com a comanda 100% quitada (bug real: baixa dada certinha
    # na comanda, mas o "saldo devedor" da cliente continuava acusando o
    # valor antigo).
    if c.status == 'fechada':
        saldo_restante = saldo_antes - valor
        _reconciliar_saldo_ajustado(c, saldo_restante)
        _sync_conta_receber(c)
    db.session.commit()
    return jsonify({'ok': True, 'comanda': _comanda_to_json(c)})


@admin_bp.route('/api/comanda/<int:comanda_id>/pag-del/<int:pag_id>', methods=['POST'])
@login_required
def api_comanda_pag_del(comanda_id, pag_id):
    from decimal import Decimal
    c = db.get_or_404(Comanda, comanda_id)
    bloqueado = _financeiro_scope_bloqueado_json(c)
    if bloqueado:
        return bloqueado
    p = db.get_or_404(PagamentoComanda, pag_id)
    if p.comanda_id != comanda_id:
        return jsonify({'ok': False, 'error': 'Pagamento não pertence a esta comanda.'}), 400
    if c.status == 'fechada':
        _reabrir_comanda(c)
    if p.forma_pagamento == 'saldo_cliente' and c.cliente_id:
        c.cliente.saldo = (c.cliente.saldo or Decimal('0')) + p.valor
    db.session.delete(p)
    db.session.commit()
    return jsonify({'ok': True, 'comanda': _comanda_to_json(c)})


@admin_bp.route('/api/categorias/<int:cat_id>/profissionais')
@login_required
def api_cat_profissionais(cat_id):
    profs = tq(Profissional).filter_by(categoria_id=cat_id, ativo=True).order_by(Profissional.nome).all()
    return jsonify([{'id': p.id, 'nome': p.nome} for p in profs])


# ── Pacotes ───────────────────────────────────────────────────────────────────

@admin_bp.route('/servicos/pacotes')
@login_required
def pacotes():
    todos = tq(Pacote).order_by(Pacote.nome).all()
    servicos = tq(Servico).filter_by(ativo=True).order_by(Servico.nome).all()
    return render_template('admin/pacotes.html', pacotes=todos, servicos=servicos)


@admin_bp.route('/api/pacotes', methods=['POST'])
@login_required
def api_pacote_criar():
    from decimal import Decimal, InvalidOperation
    data = request.get_json(silent=True) or {}
    nome = (data.get('nome') or '').strip()
    if not nome:
        return jsonify({'ok': False, 'erro': 'Nome obrigatório'}), 400

    pacote = Pacote(nome=nome, descricao=(data.get('descricao') or '').strip() or None)
    itens = data.get('itens') or []
    if not itens:
        return jsonify({'ok': False, 'erro': 'Adicione pelo menos um serviço'}), 400

    for it in itens:
        try:
            svc_id = int(it['servico_id'])
            qtd    = max(1, int(it.get('quantidade', 1)))
            val    = Decimal(_parse_valor_br(str(it.get('valor_unitario', 0)), '0'))
        except (KeyError, ValueError, InvalidOperation):
            return jsonify({'ok': False, 'erro': 'Dados de item inválidos'}), 400
        svc = db.session.get(Servico, svc_id)
        if not svc:
            return jsonify({'ok': False, 'erro': f'Serviço {svc_id} não encontrado'}), 400
        pacote.itens.append(PacoteItem(servico_id=svc_id, quantidade=qtd, valor_unitario=val))

    db.session.add(pacote)
    db.session.commit()
    return jsonify({'ok': True, 'id': pacote.id, 'valor_total': float(pacote.valor_total)})


@admin_bp.route('/api/pacotes/<int:pacote_id>', methods=['GET', 'PUT', 'DELETE'])
@login_required
def api_pacote_detalhe(pacote_id):
    from decimal import Decimal, InvalidOperation
    p = db.get_or_404(Pacote, pacote_id)

    if request.method == 'GET':
        return jsonify({
            'id': p.id, 'nome': p.nome, 'descricao': p.descricao or '',
            'ativo': p.ativo,
            'valor_total': float(p.valor_total),
            'itens': [{'id': i.id, 'servico_id': i.servico_id,
                       'servico_nome': i.servico.nome,
                       'quantidade': i.quantidade,
                       'valor_unitario': float(i.valor_unitario)} for i in p.itens],
        })

    if request.method == 'DELETE':
        if not is_administrador():
            return jsonify({'ok': False, 'erro': 'Sem permissão para excluir.'}), 403
        if p.vendas:
            return jsonify({'ok': False, 'erro': 'Pacote possui vendas e não pode ser excluído'}), 400
        db.session.delete(p)
        db.session.commit()
        return jsonify({'ok': True})

    # PUT — atualizar
    data = request.get_json(silent=True) or {}
    nome = (data.get('nome') or '').strip()
    if not nome:
        return jsonify({'ok': False, 'erro': 'Nome obrigatório'}), 400
    p.nome     = nome
    p.descricao = (data.get('descricao') or '').strip() or None
    p.ativo    = bool(data.get('ativo', True))

    itens = data.get('itens') or []
    if not itens:
        return jsonify({'ok': False, 'erro': 'Adicione pelo menos um serviço'}), 400

    p.itens.clear()
    for it in itens:
        try:
            svc_id = int(it['servico_id'])
            qtd    = max(1, int(it.get('quantidade', 1)))
            val    = Decimal(_parse_valor_br(str(it.get('valor_unitario', 0)), '0'))
        except (KeyError, ValueError, InvalidOperation):
            return jsonify({'ok': False, 'erro': 'Dados de item inválidos'}), 400
        p.itens.append(PacoteItem(servico_id=svc_id, quantidade=qtd, valor_unitario=val))

    db.session.commit()
    return jsonify({'ok': True, 'valor_total': float(p.valor_total)})


@admin_bp.route('/api/servicos/<int:servico_id>/preco')
@login_required
def api_servico_preco(servico_id):
    s = db.get_or_404(Servico, servico_id)
    return jsonify({'preco': float(s.preco) if s.preco else 0})


# ── Vendas de Pacote ─────────────────────────────────────────────────────────

@admin_bp.route('/financeiro/vendas-pacote')
@login_required
def vendas_pacote():
    q     = request.args.get('q', '').strip()
    query = tq(VendaPacote)
    if q:
        like  = f'%{q}%'
        query = query.join(VendaPacote.cliente, isouter=True).filter(
            db.or_(VendaPacote.nome_cliente.ilike(like), Cliente.nome.ilike(like),
                   VendaPacote.nome_pacote.ilike(like)))
    vendas = query.order_by(VendaPacote.data_venda.desc()).all()
    return render_template('admin/vendas_pacote.html', vendas=vendas, q=q)


@admin_bp.route('/financeiro/vendas-pacote/nova', methods=['GET', 'POST'])
@login_required
def venda_pacote_nova():
    from datetime import date
    from decimal import Decimal

    pacotes_obj = tq(Pacote).filter_by(ativo=True).order_by(Pacote.nome).all()
    profs       = tq(Profissional).filter_by(ativo=True).order_by(Profissional.nome).all()
    unidades    = tq(Unidade).filter_by(ativo=True).order_by(Unidade.nome).all()
    hoje        = date.today()

    # Serializar pacotes para JSON seguro no template
    pacotes_json = {
        p.id: {
            'nome':        p.nome,
            'valor_total': float(p.valor_total),
            'itens': [{
                'id':            it.id,
                'servico_id':    it.servico_id,
                'servico_nome':  it.servico.nome,
                'quantidade':    it.quantidade,
                'valor_unitario': float(it.valor_unitario),
            } for it in p.itens],
        }
        for p in pacotes_obj
    }

    if request.method == 'POST':
        pacote_id  = request.form.get('pacote_id', '')
        cliente_id = request.form.get('cliente_id', '')
        nome_cli   = request.form.get('nome_cliente', '').strip()
        data_str   = request.form.get('data_venda', '').strip()
        prof_id    = request.form.get('profissional_id', '')
        unid_id    = request.form.get('unidade_id', '')

        if not pacote_id:
            flash('Selecione um pacote.', 'error')
            return render_template('admin/venda_pacote_form.html',
                                   pacotes=pacotes_obj, pacotes_json=pacotes_json,
                                   profs=profs, unidades=unidades, hoje=hoje.isoformat(),
                                   formas=FORMA_PAGAMENTO)

        pacote = db.get_or_404(Pacote, int(pacote_id))
        try:
            data_venda = date.fromisoformat(data_str) if data_str else hoje
        except ValueError:
            data_venda = hoje

        # Ler valor customizado do pacote (pode ser ajustado na venda)
        valor_venda_str = _parse_valor_br(request.form.get('valor_total', ''))
        try:
            valor_venda = Decimal(valor_venda_str) if valor_venda_str else pacote.valor_total
        except Exception:
            valor_venda = pacote.valor_total

        # Criar comanda para o pagamento do pacote
        comanda = Comanda(
            codigo       = _next_codigo(),
            data         = data_venda,
            nome_cliente = nome_cli or None,
            cliente_id   = int(cliente_id) if cliente_id else None,
            profissional_id = int(prof_id) if prof_id else None,
            unidade_id   = int(unid_id) if unid_id else None,
            observacoes  = f'Venda de pacote: {pacote.nome}',
            status       = 'aberta',
        )
        comanda.itens.append(ComandaItem(
            descricao  = f'Pacote: {pacote.nome}',
            valor      = valor_venda,
            quantidade = 1,
        ))
        db.session.add(comanda)
        db.session.flush()

        # Criar VendaPacote
        venda = VendaPacote(
            pacote_id    = pacote.id,
            cliente_id   = int(cliente_id) if cliente_id else None,
            nome_cliente = nome_cli or None,
            comanda_id   = comanda.id,
            data_venda   = data_venda,
            nome_pacote  = pacote.nome,
            valor_total  = valor_venda,
            status       = 'ativo',
        )

        # Ler quantidades customizadas por item do formulário
        for item in pacote.itens:
            qtd_key = f'qtd_item_{item.id}'
            try:
                qtd = max(1, int(request.form.get(qtd_key, item.quantidade)))
            except ValueError:
                qtd = item.quantidade
            venda.itens.append(VendaPacoteItem(
                pacote_item_id   = item.id,
                servico_id       = item.servico_id,
                descricao        = item.servico.nome,
                quantidade_total = qtd,
                quantidade_usada = 0,
            ))

        db.session.add(venda)

        # Registrar pagamentos informados no formulário
        formas_vals   = request.form.getlist('pagamento_forma[]')
        valores_vals  = request.form.getlist('pagamento_valor[]')
        parcelas_vals = request.form.getlist('pagamento_parcelas[]')
        total_pago = Decimal('0')
        for forma, valor_str, parc_str in zip(formas_vals, valores_vals, parcelas_vals):
            forma = forma.strip()
            if not forma:
                continue
            try:
                v = Decimal(_parse_valor_br(valor_str, '0'))
            except Exception:
                continue
            if v <= 0:
                continue
            try:
                parc = max(1, int(parc_str))
            except (ValueError, TypeError):
                parc = 1
            comanda.pagamentos.append(PagamentoComanda(
                forma_pagamento = forma,
                valor           = v,
                parcelas        = parc,
                data_pagamento  = data_venda,
            ))
            total_pago += v

        # Validação servidor: pelo menos um pagamento obrigatório
        if total_pago <= 0:
            flash('Informe ao menos uma forma de pagamento antes de registrar a venda.', 'error')
            return render_template('admin/venda_pacote_form.html',
                                   pacotes=pacotes_obj, pacotes_json=pacotes_json,
                                   profs=profs, unidades=unidades, hoje=hoje.isoformat(),
                                   formas=FORMA_PAGAMENTO)

        # Fecha a comanda e aplica diferença no saldo da cliente
        # (excesso → crédito; déficit → dívida), replicando o comportamento de _fechar_comanda
        _fechar_comanda(comanda)

        db.session.commit()

        saldo_diff = valor_venda - total_pago
        if saldo_diff > 0:
            flash(f'Pacote "{pacote.nome}" vendido! Saldo devedor de R$ {saldo_diff:.2f} registrado para a cliente.', 'success')
        elif saldo_diff < 0:
            flash(f'Pacote "{pacote.nome}" vendido! Crédito de R$ {abs(saldo_diff):.2f} adicionado à carteira da cliente.', 'success')
        else:
            flash(f'Pacote "{pacote.nome}" vendido e pago integralmente!', 'success')
        return redirect(url_for('admin.venda_pacote_detalhe', venda_id=venda.id))

    return render_template('admin/venda_pacote_form.html',
                           pacotes=pacotes_obj, pacotes_json=pacotes_json,
                           profs=profs, unidades=unidades, hoje=hoje.isoformat(),
                           formas=FORMA_PAGAMENTO)


@admin_bp.route('/financeiro/vendas-pacote/<int:venda_id>')
@login_required
def venda_pacote_detalhe(venda_id):
    v = db.get_or_404(VendaPacote, venda_id)
    return render_template('admin/venda_pacote_detalhe.html', v=v)


@admin_bp.route('/financeiro/vendas-pacote/<int:venda_id>/itens/<int:item_id>/usar', methods=['POST'])
@login_required
def venda_pacote_usar_sessao(venda_id, item_id):
    venda = db.get_or_404(VendaPacote, venda_id)
    item  = db.get_or_404(VendaPacoteItem, item_id)
    if item.venda_pacote_id != venda_id:
        return jsonify({'ok': False, 'erro': 'Item não pertence à venda'}), 400
    qtd = int(request.form.get('quantidade', 1))
    if item.quantidade_usada + qtd > item.quantidade_total:
        flash('Quantidade excede as sessões disponíveis.', 'error')
        return redirect(url_for('admin.venda_pacote_detalhe', venda_id=venda_id))
    item.quantidade_usada += qtd
    # Atualizar status da venda se todas sessões foram usadas
    if venda.sessoes_restantes - qtd <= 0:
        venda.status = 'concluido'
    db.session.commit()
    flash('Sessão registrada com sucesso.', 'success')
    return redirect(url_for('admin.venda_pacote_detalhe', venda_id=venda_id))


@admin_bp.route('/financeiro/vendas-pacote/<int:venda_id>/cancelar', methods=['POST'])
@login_required
def venda_pacote_cancelar(venda_id):
    v = db.get_or_404(VendaPacote, venda_id)
    v.status = 'cancelado'
    db.session.commit()
    flash('Venda de pacote cancelada.', 'success')
    return redirect(url_for('admin.venda_pacote_detalhe', venda_id=venda_id))


@admin_bp.route('/api/clientes/busca')
@login_required
def api_clientes_busca():
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])
    filtros = [Cliente.nome.ilike(f'%{q}%')]
    q_digitos = re.sub(r'\D', '', q)
    if len(q_digitos) >= 2:
        tel_normalizado = _tel_normalizado_sql(Cliente.telefone)
        filtros.append(tel_normalizado.ilike(f'%{q_digitos}%'))
    clientes = (tq(Cliente)
                .filter(db.or_(*filtros), Cliente.bloqueado == False)
                .order_by(Cliente.nome)
                .limit(10).all())
    return jsonify([{'id': c.id, 'nome': c.nome, 'telefone': c.telefone or ''} for c in clientes])


@admin_bp.route('/api/clientes/<int:cliente_id>/pacotes-ativos')
@login_required
def api_cliente_pacotes_ativos(cliente_id):
    vendas = tq(VendaPacote).filter_by(cliente_id=cliente_id, status='ativo').all()
    result = []
    for v in vendas:
        for item in v.itens:
            # Sessões já agendadas (não canceladas/faltou) mas ainda não concluídas via comanda
            agendadas = (tq(Agendamento)
                .filter_by(venda_pacote_item_id=item.id)
                .filter(Agendamento.status.in_(['agendado', 'confirmado']))
                .count())
            disponivel = item.quantidade_restante - agendadas
            if disponivel <= 0:
                continue
            dur_min = 60
            if item.servico:
                dur_min = (item.servico.duracao_horas or 1) * 60 + (item.servico.duracao_minutos or 0)
            result.append({
                'venda_pacote_item_id': item.id,
                'servico_id':          item.servico_id,
                'pacote_nome':         v.nome_pacote,
                'total':               item.quantidade_total,
                'usadas':              item.quantidade_usada,
                'agendadas':           agendadas,
                'disponivel':          disponivel,
                'dur_min':             dur_min,
            })
    return jsonify(result)


# ── Clientes ──────────────────────────────────────────────────────────────────

_CLIENTES_PER_PAGE_OPTIONS = [50, 100, 150, 200, 300, 500, 1000, 5000]
_CLIENTES_SORT_COLS = {
    'nome':       Cliente.nome,
    'telefone':   Cliente.telefone,
    'aniversario':Cliente.aniversario,
    'cidade':     Cliente.cidade,
    'created_at': Cliente.created_at,
}

@admin_bp.route('/clientes')
@login_required
def clientes():
    q         = request.args.get('q', '').strip()
    q_field   = request.args.get('q_field', 'todos')
    bloqueado = request.args.get('bloqueado', '')
    sort      = request.args.get('sort', 'nome')
    order     = request.args.get('order', 'asc')
    try:
        per_page = int(request.args.get('per_page', 50))
    except (ValueError, TypeError):
        per_page = 50
    if per_page not in _CLIENTES_PER_PAGE_OPTIONS:
        per_page = 50
    try:
        page = max(1, int(request.args.get('page', 1)))
    except (ValueError, TypeError):
        page = 1

    query = tq(Cliente)
    if q:
        like = f'%{q}%'
        if q_field == 'nome':
            query = query.filter(Cliente.nome.ilike(like))
        elif q_field == 'telefone':
            query = query.filter(Cliente.telefone.ilike(like))
        elif q_field == 'email':
            query = query.filter(Cliente.email.ilike(like))
        elif q_field == 'cidade':
            query = query.filter(Cliente.cidade.ilike(like))
        else:
            query = query.filter(db.or_(
                Cliente.nome.ilike(like),
                Cliente.telefone.ilike(like),
                Cliente.email.ilike(like),
                Cliente.cidade.ilike(like),
            ))
    if bloqueado == '1':
        query = query.filter_by(bloqueado=True)
    elif bloqueado == '0':
        query = query.filter_by(bloqueado=False)

    sort_col = _CLIENTES_SORT_COLS.get(sort, Cliente.nome)
    sort_col = sort_col.desc() if order == 'desc' else sort_col.asc()

    pagination = query.order_by(sort_col).paginate(
        page=page, per_page=per_page, error_out=False
    )
    return render_template('admin/clientes.html',
        clientes=pagination.items,
        pagination=pagination,
        q=q, q_field=q_field,
        bloqueado=bloqueado,
        sort=sort, order=order,
        per_page=per_page,
        per_page_options=_CLIENTES_PER_PAGE_OPTIONS,
    )


@admin_bp.route('/clientes/excluir-em-lote', methods=['POST'])
@login_required
def clientes_excluir_em_lote():
    ids_raw = request.form.get('ids', '')
    ids = [int(x) for x in ids_raw.split(',') if x.strip().isdigit()]
    if ids:
        tq(Cliente).filter(Cliente.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()
        flash(f'{len(ids)} cliente(s) excluído(s).', 'success')
    return redirect(url_for('admin.clientes'))


_MESES = {
    1:'Janeiro', 2:'Fevereiro', 3:'Março',    4:'Abril',
    5:'Maio',    6:'Junho',     7:'Julho',     8:'Agosto',
    9:'Setembro',10:'Outubro',  11:'Novembro', 12:'Dezembro',
}


def _query_aniversariantes(periodo, mes_param):
    from datetime import date, timedelta
    today    = date.today()
    tomorrow = today + timedelta(days=1)
    base = tq(Cliente).filter(Cliente.aniversario.isnot(None), Cliente.bloqueado == False)
    if periodo == 'hoje':
        return base.filter(
            db.extract('month', Cliente.aniversario) == today.month,
            db.extract('day',   Cliente.aniversario) == today.day,
        ).order_by(Cliente.nome).all()
    if periodo == 'amanha':
        return base.filter(
            db.extract('month', Cliente.aniversario) == tomorrow.month,
            db.extract('day',   Cliente.aniversario) == tomorrow.day,
        ).order_by(Cliente.nome).all()
    if periodo == 'outro':
        try:
            m = int(mes_param); assert 1 <= m <= 12
        except Exception:
            m = today.month
        return base.filter(
            db.extract('month', Cliente.aniversario) == m,
        ).order_by(db.extract('day', Cliente.aniversario)).all()
    if periodo == 'todos':
        return base.order_by(
            db.extract('month', Cliente.aniversario),
            db.extract('day',   Cliente.aniversario),
        ).all()
    # default: mes
    return base.filter(
        db.extract('month', Cliente.aniversario) == today.month,
    ).order_by(db.extract('day', Cliente.aniversario)).all()


@admin_bp.route('/clientes/aniversariantes')
@login_required
def aniversariantes():
    from datetime import date
    today     = date.today()
    periodo   = request.args.get('periodo', 'mes')
    mes_param = request.args.get('mes', str(today.month))

    clientes_list = _query_aniversariantes(periodo, mes_param)

    titulo_map = {
        'hoje':   'Aniversariantes de Hoje',
        'amanha': 'Aniversariantes de Amanhã',
        'mes':    f'Aniversariantes de {_MESES[today.month]}',
        'todos':  'Todos os Aniversariantes',
    }
    if periodo == 'outro':
        try:
            m = int(mes_param); assert 1 <= m <= 12
        except Exception:
            m = today.month
        titulo = f'Aniversariantes de {_MESES[m]}'
    else:
        titulo = titulo_map.get(periodo, 'Aniversariantes')

    birthday_msg = _get_setting('birthday_message', _DEFAULT_BIRTHDAY_MSG)
    return render_template('admin/aniversariantes.html',
        clientes=clientes_list, periodo=periodo, mes_param=mes_param,
        titulo=titulo, today=today, meses=_MESES, birthday_msg=birthday_msg,
    )


@admin_bp.route('/clientes/aniversariantes/export.csv')
@login_required
def aniversariantes_export():
    import io, csv
    from datetime import date
    from flask import Response
    today     = date.today()
    periodo   = request.args.get('periodo', 'mes')
    mes_param = request.args.get('mes', str(today.month))
    lista     = _query_aniversariantes(periodo, mes_param)

    buf = io.StringIO()
    w   = csv.writer(buf)
    w.writerow(['Nome','Telefone','Nascimento','Sexo','Endereço','Número','Cidade','Estado'])
    for c in lista:
        w.writerow([
            c.nome, c.telefone or '',
            c.aniversario.strftime('%d/%m/%Y') if c.aniversario else '',
            c.sexo or '', c.endereco or '', c.numero or '',
            c.cidade or '', c.estado or '',
        ])
    return Response(buf.getvalue(), mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=aniversariantes.csv'})


_CSV_COL_MAP = {
    'nome':             ['nome', 'name', 'cliente'],
    'telefone':         ['telefone', 'fone', 'celular', 'whatsapp', 'tel'],
    'email':            ['email', 'e-mail'],
    'cpf':              ['cpf'],
    'aniversario':      ['aniversario', 'aniversário', 'nascimento', 'data_nascimento', 'data nascimento', 'data de nascimento', 'birthday'],
    'sexo':             ['sexo', 'genero', 'gênero', 'género'],
    'cep':              ['cep'],
    'endereco':         ['endereco', 'endereço', 'rua', 'logradouro'],
    'numero':           ['numero', 'número', 'num', 'nº'],
    'complemento':      ['complemento', 'compl'],
    'bairro':           ['bairro'],
    'cidade':           ['cidade', 'city'],
    'estado':           ['estado', 'uf'],
    'descricao':        ['descricao', 'descrição', 'obs', 'observacao', 'observação', 'notas', 'descritivo'],
    'telefone_fixo':    ['telefone_fixo', 'fixo', 'tel_fixo'],
    'telefone_celular': ['telefone_celular', 'celular2', 'cel2'],
    'como_conheceu':    ['como_conheceu', 'como conheceu', 'indicacao', 'indicação', 'origem'],
}


def _map_csv_headers(headers):
    """Mapeia cabeçalhos do CSV para campos do modelo, case-insensitive."""
    mapping = {}
    for h in headers:
        h_norm = h.strip().lower()
        for field, aliases in _CSV_COL_MAP.items():
            if h_norm in aliases:
                mapping[h.strip()] = field
                break
    return mapping


# Limites de tamanho por campo (espelha o modelo Cliente)
_FIELD_MAXLEN = {
    'nome': 100, 'telefone': 20, 'email': 120, 'cpf': 14,
    'cep': 9, 'endereco': 150, 'numero': 10, 'complemento': 80,
    'bairro': 80, 'cidade': 80, 'estado': 2,
    'telefone_fixo': 20, 'telefone_celular': 20, 'como_conheceu': 150,
}

def _trunc(value, field):
    if not value:
        return value
    limit = _FIELD_MAXLEN.get(field)
    return value[:limit] if limit and len(value) > limit else value


def _parse_date_flexible(s):
    from datetime import date as _date
    s = s.strip()
    if not s or s in ('--/--/----', '--/--/--') or '-0001' in s:
        return None
    for fmt in ('%d/%m/%Y', '%Y-%m-%d', '%d-%m-%Y', '%d/%m/%y'):
        try:
            d = datetime.strptime(s, fmt).date()
            if d.year < 1900 or d > _date.today():
                return None
            return d
        except ValueError:
            pass
    return None


def _normalize_sexo(s):
    s = (s or '').strip().lower()
    if s in ('f', 'fem', 'feminino'):
        return 'F'
    if s in ('m', 'masc', 'masculino'):
        return 'M'
    return None


@admin_bp.route('/clientes/template.csv')
@login_required
def clientes_csv_template():
    import io, csv
    from flask import Response
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['Nome', 'Telefone', 'Email', 'CPF', 'Aniversario', 'Sexo',
                'CEP', 'Endereco', 'Numero', 'Complemento', 'Bairro', 'Cidade', 'Estado',
                'Descricao', 'Telefone_fixo', 'Como_conheceu'])
    w.writerow(['Maria Silva', '(35) 99999-0001', 'maria@email.com', '123.456.789-00',
                '15/06/1990', 'F', '37010-000', 'Rua das Flores', '123', 'Apto 2',
                'Centro', 'Varginha', 'MG', '', '', 'Indicação'])
    return Response(
        '﻿' + buf.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=template_clientes.csv'},
    )


@admin_bp.route('/clientes/importar-csv', methods=['GET', 'POST'])
@login_required
def clientes_importar_csv():
    import io, csv as csv_mod
    if request.method == 'GET':
        return render_template('admin/clientes_importar.html')

    arquivo = request.files.get('arquivo')
    if not arquivo or not arquivo.filename:
        flash('Selecione um arquivo CSV.', 'error')
        return render_template('admin/clientes_importar.html')

    modo_duplicata = request.form.get('modo_duplicata', 'pular')  # pular | atualizar

    try:
        raw = arquivo.read()
        try:
            texto = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            texto = raw.decode('latin-1')

        # Detecta delimitador (ponto-e-vírgula ou vírgula)
        amostra = texto[:2048]
        delimitador = ';' if amostra.count(';') >= amostra.count(',') else ','

        reader = csv_mod.DictReader(io.StringIO(texto), delimiter=delimitador)
        headers = reader.fieldnames or []
        col_map = _map_csv_headers(headers)

        if 'nome' not in col_map.values():
            flash('Coluna "Nome" não encontrada no CSV. Verifique o arquivo.', 'error')
            return render_template('admin/clientes_importar.html')
        if 'telefone' not in col_map.values():
            flash('Coluna "Telefone" não encontrada no CSV. Verifique o arquivo.', 'error')
            return render_template('admin/clientes_importar.html')

        criados = 0
        atualizados = 0
        pulados = 0
        erros = []

        for i, row in enumerate(reader, start=2):
            def get(field):
                for h, f in col_map.items():
                    if f == field:
                        return (row.get(h) or '').strip()
                return ''

            nome = get('nome')
            telefone = get('telefone')

            if not nome or not telefone:
                erros.append(f'Linha {i}: nome e telefone são obrigatórios (ignorada).')
                continue

            existente = tq(Cliente).filter_by(telefone=telefone).first()

            if existente:
                if modo_duplicata == 'pular':
                    pulados += 1
                    continue
                c = existente
            else:
                c = Cliente()

            def tget(field):
                return _trunc(get(field) or None, field)

            c.nome             = _trunc(nome, 'nome')
            c.telefone         = _trunc(telefone, 'telefone')
            c.email            = tget('email') or (c.email if existente else None)
            c.cpf              = tget('cpf') or (c.cpf if existente else None)
            c.aniversario      = _parse_date_flexible(get('aniversario')) or (c.aniversario if existente else None)
            c.sexo             = _normalize_sexo(get('sexo')) or (c.sexo if existente else None)
            c.cep              = tget('cep') or (c.cep if existente else None)
            c.endereco         = tget('endereco') or (c.endereco if existente else None)
            c.numero           = tget('numero') or (c.numero if existente else None)
            c.complemento      = tget('complemento') or (c.complemento if existente else None)
            c.bairro           = tget('bairro') or (c.bairro if existente else None)
            c.cidade           = tget('cidade') or (c.cidade if existente else None)
            c.estado           = tget('estado') or (c.estado if existente else None)
            c.descricao        = get('descricao') or (c.descricao if existente else None)
            c.telefone_fixo    = tget('telefone_fixo') or (c.telefone_fixo if existente else None)
            c.telefone_celular = tget('telefone_celular') or (c.telefone_celular if existente else None)
            c.como_conheceu    = tget('como_conheceu') or (c.como_conheceu if existente else None)
            c.updated_at       = datetime.utcnow()

            if existente:
                atualizados += 1
            else:
                db.session.add(c)
                criados += 1

        db.session.commit()

        resumo = f'{criados} criado(s), {atualizados} atualizado(s), {pulados} pulado(s).'
        flash(f'Importação concluída: {resumo}', 'success')
        if erros:
            for e in erros[:10]:
                flash(e, 'warning')
            if len(erros) > 10:
                flash(f'... e mais {len(erros) - 10} erro(s) omitido(s).', 'warning')

        return redirect(url_for('admin.clientes'))

    except Exception as exc:
        db.session.rollback()
        flash(f'Erro ao processar o arquivo: {exc}', 'error')
        return render_template('admin/clientes_importar.html')


@admin_bp.route('/clientes/novo', methods=['GET', 'POST'])
@login_required
def cliente_novo():
    if request.method == 'POST':
        c = _build_cliente(Cliente())
        if c:
            db.session.add(c)
            db.session.commit()
            flash('Cliente cadastrado com sucesso.', 'success')
            return redirect(url_for('admin.cliente_detalhe', cliente_id=c.id))
    return render_template('admin/cliente_form.html', c=None, leads_rel=[])


@admin_bp.route('/clientes/<int:cliente_id>', methods=['GET', 'POST'])
@login_required
def cliente_detalhe(cliente_id):
    c = db.get_or_404(Cliente, cliente_id)
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'excluir':
            db.session.delete(c)
            db.session.commit()
            flash('Cliente excluído.', 'success')
            return redirect(url_for('admin.clientes'))
        updated = _build_cliente(c)
        if updated:
            db.session.commit()
            flash('Cliente atualizado com sucesso.', 'success')
            return redirect(url_for('admin.cliente_detalhe', cliente_id=c.id))

    digits = ''.join(ch for ch in (c.telefone or '') if ch.isdigit())
    if len(digits) >= 8:
        leads_rel = (tq(Lead)
                     .filter(Lead.phone.like(f'%{digits[-8:]}'))
                     .order_by(Lead.created_at.desc()).limit(10).all())
    else:
        leads_rel = []

    # Auto-backfill: link agendamentos/comandas that match by phone but have no cliente_id
    from decimal import Decimal
    _bf_changed = False
    if len(digits) >= 8:
        phone_tail = digits[-8:]
        unlinked_ags = (tq(Agendamento)
                        .filter(
                            Agendamento.cliente_id.is_(None),
                            Agendamento.telefone.like(f'%{phone_tail}')
                        ).all())
        for ag in unlinked_ags:
            ag.cliente_id = c.id
            _bf_changed = True
            cmd = ag.comanda
            if cmd and cmd.cliente_id is None:
                cmd.cliente_id = c.id
                if cmd.status == 'fechada' and cmd.saldo_ajustado is None:
                    novo_aj = cmd.saldo
                    if novo_aj != 0:
                        c.saldo = (c.saldo or Decimal('0')) - novo_aj
                        cmd.saldo_ajustado = novo_aj
    # Fix comandas whose agendamento is already linked to this client but comanda.cliente_id is null
    for ag in c.agendamentos:
        cmd = ag.comanda
        if cmd and cmd.cliente_id is None:
            cmd.cliente_id = c.id
            _bf_changed = True
            if cmd.status == 'fechada' and cmd.saldo_ajustado is None:
                novo_aj = cmd.saldo
                if novo_aj != 0:
                    c.saldo = (c.saldo or Decimal('0')) - novo_aj
                    cmd.saldo_ajustado = novo_aj
    if _bf_changed:
        db.session.commit()

    vendas_ativas = tq(VendaPacote).filter_by(cliente_id=c.id, status='ativo').all()

    comandas_hist = (tq(Comanda)
                     .filter_by(cliente_id=c.id)
                     .order_by(Comanda.data.desc())
                     .limit(30).all())
    total_gasto = sum(
        (cmd.valor_total - (cmd.desconto or Decimal('0')))
        for cmd in comandas_hist if cmd.status == 'fechada'
    ) or Decimal('0')

    recebimentos = (tq(RecebimentoCliente)
                    .filter_by(cliente_id=c.id)
                    .order_by(RecebimentoCliente.data.desc())
                    .all())

    agendamentos_cli = (tq(Agendamento)
                        .filter_by(cliente_id=c.id)
                        .order_by(Agendamento.data.desc())
                        .all())

    visitas  = sum(1 for cmd in comandas_hist if cmd.status == 'fechada')
    msgs_wa  = [a for a in agendamentos_cli if a.lembrete_enviado]

    from datetime import date as _date
    return render_template('admin/cliente_form.html', c=c, leads_rel=leads_rel,
                           anamnese=c.anamnese_capilar,
                           anamnese_corporal=c.anamnese_corporal,
                           vendas_pacote=vendas_ativas,
                           comandas_hist=comandas_hist,
                           total_gasto=total_gasto,
                           recebimentos=recebimentos,
                           formas=FORMA_PAGAMENTO,
                           hoje=_date.today().isoformat(),
                           agendamentos_cli=agendamentos_cli,
                           visitas=visitas,
                           msgs_wa=msgs_wa)


@admin_bp.route('/clientes/<int:cliente_id>/receber-saldo', methods=['POST'])
@login_required
def cliente_receber_saldo(cliente_id):
    from datetime import date
    from decimal import Decimal
    c = db.get_or_404(Cliente, cliente_id)
    valor_str = _parse_valor_br(request.form.get('valor', ''))
    forma     = request.form.get('forma_pagamento', '').strip()
    data_str  = request.form.get('data', date.today().isoformat()).strip()
    obs       = request.form.get('observacao', '').strip() or None
    try:
        valor    = Decimal(valor_str)
        data_rec = date.fromisoformat(data_str)
    except Exception:
        flash('Dados inválidos.', 'error')
        return redirect(url_for('admin.cliente_detalhe', cliente_id=cliente_id) + '#saldo')
    if valor <= 0:
        flash('O valor deve ser positivo.', 'error')
        return redirect(url_for('admin.cliente_detalhe', cliente_id=cliente_id) + '#saldo')
    if not forma:
        flash('Selecione a forma de pagamento.', 'error')
        return redirect(url_for('admin.cliente_detalhe', cliente_id=cliente_id) + '#saldo')
    c.saldo = (c.saldo or Decimal('0')) + valor
    db.session.add(RecebimentoCliente(
        cliente_id=cliente_id, valor=valor,
        forma_pagamento=forma, data=data_rec, observacao=obs
    ))
    db.session.commit()
    flash(f'Recebimento de R$ {float(valor):.2f} registrado com sucesso.'.replace('.', ','), 'success')
    return redirect(url_for('admin.cliente_detalhe', cliente_id=cliente_id) + '#saldo')


@admin_bp.route('/clientes/<int:cliente_id>/anamnese', methods=['POST'])
@login_required
def cliente_anamnese(cliente_id):
    c = db.get_or_404(Cliente, cliente_id)
    ana = c.anamnese_capilar or AnamneseCapilar(cliente_id=cliente_id)

    def csv(field):
        return ','.join(request.form.getlist(field)) or None

    ana.tipo                   = request.form.get('tipo')               or None
    ana.caracteristica         = request.form.get('caracteristica')     or None
    ana.pigmentacao            = request.form.get('pigmentacao')        or None
    ana.tipo_cabelo            = request.form.get('tipo_cabelo')        or None
    ana.comprimento            = request.form.get('comprimento', '').strip()  or None
    ana.elasticidade           = request.form.get('elasticidade', '').strip() or None
    ana.porosidade             = request.form.get('porosidade', '').strip()   or None
    ana.volume                 = request.form.get('volume', '').strip()       or None
    ana.espessura_fio          = request.form.get('espessura_fio', '').strip()or None
    ana.resistencia            = request.form.get('resistencia', '').strip()  or None
    ana.condicao               = csv('condicao')
    ana.obs_condicao           = request.form.get('obs_condicao', '').strip() or None
    ana.patologia              = csv('patologia')
    ana.obs_patologia          = request.form.get('obs_patologia', '').strip()or None
    ana.tempo_surgiu           = request.form.get('tempo_surgiu', '').strip() or None
    ana.toma_medicamento       = request.form.get('toma_medicamento', '').strip() or None
    ana.procurou_medico        = request.form.get('procurou_medico')    or None
    ana.diagnostico            = request.form.get('diagnostico', '').strip()  or None
    ana.antecedentes_alergicos = csv('antecedentes_alergicos')
    ana.obs_antecedentes       = request.form.get('obs_antecedentes', '').strip() or None
    ana.tratamentos_atuais     = csv('tratamentos_atuais')
    ana.medicamentos_3meses    = request.form.get('medicamentos_3meses', '').strip() or None
    ana.updated_at             = datetime.utcnow()

    db.session.add(ana)
    db.session.commit()
    flash('Anamnese capilar salva com sucesso.', 'success')
    return redirect(url_for('admin.cliente_detalhe', cliente_id=c.id) + '#tab-anamnese')


@admin_bp.route('/clientes/<int:cliente_id>/anamnese-corporal', methods=['POST'])
@login_required
def cliente_anamnese_corporal(cliente_id):
    c = db.get_or_404(Cliente, cliente_id)
    anc = c.anamnese_corporal or AnamneseCorporal(cliente_id=cliente_id)

    def csv(field):
        return ','.join(request.form.getlist(field)) or None

    anc.motivo_visita                 = request.form.get('motivo_visita', '').strip()              or None
    anc.tratamentos_anteriores        = request.form.get('tratamentos_anteriores')                  or None
    anc.quais_tratamentos_anteriores  = request.form.get('quais_tratamentos_anteriores', '').strip()or None
    anc.resultados_tratamentos        = request.form.get('resultados_tratamentos', '').strip()       or None
    anc.antecedentes_pessoais         = csv('antecedentes_pessoais')
    anc.antecedentes_familiares       = csv('antecedentes_familiares')
    anc.antecedentes_alergicos        = request.form.get('antecedentes_alergicos')                  or None
    anc.quais_antecedentes_alergicos  = request.form.get('quais_antecedentes_alergicos', '').strip()or None
    anc.antecedentes_cirurgicos       = request.form.get('antecedentes_cirurgicos')                 or None
    anc.quais_antecedentes_cirurgicos = request.form.get('quais_antecedentes_cirurgicos', '').strip()or None
    anc.atividade_fisica              = request.form.get('atividade_fisica')                        or None
    anc.frequencia_atividade          = request.form.get('frequencia_atividade', '').strip()        or None
    anc.horas_sono                    = request.form.get('horas_sono', '').strip()                  or None
    anc.toma_alcool                   = request.form.get('toma_alcool')                             or None
    anc.fuma                          = request.form.get('fuma')                                    or None
    anc.preenchimento                 = request.form.get('preenchimento')                           or None
    anc.toma_sol                      = request.form.get('toma_sol')                                or None
    anc.roupas_apertadas              = request.form.get('roupas_apertadas')                        or None
    anc.tipo_alimentacao              = csv('tipo_alimentacao')
    anc.muito_apetite                 = request.form.get('muito_apetite')                           or None
    anc.intestino_preso               = request.form.get('intestino_preso')                         or None
    anc.consumo_agua                  = request.form.get('consumo_agua')                            or None
    anc.urina                         = request.form.get('urina')                                   or None
    anc.posicao_dia                   = request.form.get('posicao_dia', '').strip()                 or None
    anc.usa_diu                       = request.form.get('usa_diu')                                 or None
    anc.gravidez                      = request.form.get('gravidez')                                or None
    anc.menopausa                     = request.form.get('menopausa')                               or None
    anc.num_gestacoes                 = request.form.get('num_gestacoes', '').strip()               or None
    anc.menstruacao_regular           = request.form.get('menstruacao_regular')                     or None
    anc.uso_medicamentos              = request.form.get('uso_medicamentos')                        or None
    anc.quais_remedios                = request.form.get('quais_remedios', '').strip()              or None
    anc.updated_at                    = datetime.utcnow()

    db.session.add(anc)
    db.session.commit()
    flash('Anamnese corporal salva com sucesso.', 'success')
    return redirect(url_for('admin.cliente_detalhe', cliente_id=c.id) + '#tab-anamnese-corporal')


def _build_cliente(c):
    from datetime import date as _date
    nome     = request.form.get('nome', '').strip()
    telefone = request.form.get('telefone', '').strip()
    if not nome or not telefone:
        flash('Nome e telefone são obrigatórios.', 'error')
        return None

    aniversario = None
    aniv_str = request.form.get('aniversario', '').strip()
    if aniv_str:
        try:
            parts = aniv_str.split('-')
            aniversario = _date(int(parts[0]), int(parts[1]), int(parts[2]))
        except Exception:
            pass

    c.nome             = nome
    c.telefone         = telefone
    c.email            = request.form.get('email', '').strip()            or None
    c.cpf              = request.form.get('cpf', '').strip()              or None
    c.aniversario      = aniversario
    c.sexo             = request.form.get('sexo', '')                     or None
    c.bloqueado        = bool(request.form.get('bloqueado'))
    c.cep              = request.form.get('cep', '').strip()              or None
    c.endereco         = request.form.get('endereco', '').strip()         or None
    c.numero           = request.form.get('numero', '').strip()           or None
    c.complemento      = request.form.get('complemento', '').strip()      or None
    c.bairro           = request.form.get('bairro', '').strip()           or None
    c.cidade           = request.form.get('cidade', '').strip()           or None
    c.estado           = request.form.get('estado', '')                   or None
    c.descricao        = request.form.get('descricao', '').strip()        or None
    c.telefone_fixo    = request.form.get('telefone_fixo', '').strip()    or None
    c.telefone_celular = request.form.get('telefone_celular', '').strip() or None
    c.como_conheceu    = request.form.get('como_conheceu', '').strip()    or None
    c.updated_at       = datetime.utcnow()
    return c


# ── Central de Ajuda ──────────────────────────────────────────────────────────
# Manuais em content/ajuda/<slug>/manual.md, carregados por admin/ajuda.py —
# adicionar um manual novo não mexe em código nenhum aqui (ver
# content/ajuda/README.md).

@admin_bp.route('/ajuda')
@login_required
def ajuda_central():
    manuais = ajuda.listar_manuais()
    grupos = []
    for modulo_slug, modulo_nome in ajuda.MODULOS_VALIDOS:
        manuais_do_modulo = [m for m in manuais if m['modulo'] == modulo_slug]
        if manuais_do_modulo:
            grupos.append({'modulo': modulo_slug, 'modulo_nome': modulo_nome, 'manuais': manuais_do_modulo})
    return render_template('admin/ajuda_central.html', grupos=grupos, ajuda=ajuda)


@admin_bp.route('/ajuda/<slug>')
@login_required
def ajuda_manual(slug):
    manual = ajuda.obter_manual(slug)
    if not manual:
        return render_template('admin/ajuda_manual.html', manual=None, slug=slug), 404
    return render_template('admin/ajuda_manual.html', manual=manual, slug=slug)


@admin_bp.route('/ajuda/<slug>/secao/<ancora>')
@login_required
def ajuda_secao(slug, ancora):
    """HTML parcial de uma seção de um manual (só o trecho entre um <h2> e
    o próximo) — usado pelo painel lateral de ajuda contextual (help_link),
    que mostra só aquele pedaço sem sair da tela nem perder o formulário."""
    manual = ajuda.obter_manual(slug)
    if not manual:
        abort(404)
    secao = ajuda.obter_secao_html(manual, ancora)
    if not secao:
        abort(404)
    return render_template('admin/_ajuda_secao_parcial.html', manual=manual, secao=secao, ancora=ancora)


@admin_bp.route('/ajuda/<slug>/feedback', methods=['POST'])
@login_required
def ajuda_feedback(slug):
    manual = ajuda.obter_manual(slug)
    if not manual:
        abort(404)
    payload = request.get_json(silent=True) or {}
    util = bool(payload.get('util') or request.form.get('util') == '1')
    # TODO: hoje não existe nenhuma tabela genérica de eventos no projeto
    # pra reaproveitar aqui — se algum dia precisarmos analisar quais
    # manuais mais ajudam (ou confundem), vale criar um AjudaFeedback
    # (slug, util, usuario_id, criado_em) e trocar este log por uma linha
    # nela.
    current_app.logger.info('Feedback de ajuda: manual=%s util=%s usuario_id=%s',
                             slug, util, current_user.id)
    return jsonify({'ok': True})
