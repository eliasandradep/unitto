from flask import Blueprint, g, request

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

from .tenant import set_tenant_context


@admin_bp.before_request
def _set_tenant():
    set_tenant_context()


# Endpoints que não precisam de assinatura ativa
_SKIP_SUBSCRIPTION_CHECK = frozenset({
    'admin.login', 'admin.logout', 'admin.setup',
    'admin.boas_vindas',
})

# Telas de CATÁLOGO: administrador E atendente têm acesso (ver
# PERFIL_ACESSO/tem_acesso_catalogo() em permissions.py). Exclusão dentro
# delas continua restrita a administrador via checagem explícita na própria
# rota (is_administrador()), já que lá a exclusão é uma ação (action=delete/
# excluir, ou método DELETE) dentro do mesmo endpoint de listar/criar/editar,
# não um endpoint separado.
_CATALOGO_ENDPOINTS = frozenset({
    'servicos', 'servicos_importar_csv', 'servico_novo', 'servico_detalhe',
    'categorias',
    'produtos', 'produto_novo', 'produto_detalhe', 'produto_categorias',
    'profissionais', 'profissional_novo', 'profissional_detalhe',
    'unidades',
    'expedientes', 'expediente_novo', 'expediente_detalhe',
    'pacotes', 'api_pacote_criar', 'api_pacote_detalhe', 'api_servico_preco',
    'api_cat_profissionais',
})

# Endpoints reservados a perfil 'administrador' — telas de configuração/gestão
# do negócio, sem sentido para quem só atende clientes (Agenda/Comissões/
# Financeiro têm suas próprias regras de escopo, aplicadas nas rotas).
_ADMIN_ONLY_ENDPOINTS = frozenset({
    'users', 'user_new', 'user_edit', 'user_delete',
    'metrics',
    'configuracoes',
    'themes', 'theme_set',
    'profissional_resetar_senha',
    'profissional_comissao_add', 'profissional_comissao_delete',
    'profissional_escala_data', 'profissional_escalas',
    'profissional_escala_add', 'profissional_escala_delete',
    'expediente_excluir',
    'boas_vindas',
    # Excluir conta a pagar/receber fica só pra administrador, mesmo pra quem
    # tem financeiro_scope() == 'full' (recepção) — mesmo padrão de exclusão
    # mais restrita usado em catálogo e em comanda_excluir.
    'conta_pagar_excluir', 'conta_receber_excluir',
    'integracoes', 'integracoes_meta_conectar', 'integracoes_meta_callback',
    'integracoes_meta_desconectar',
    'integracoes_meta_ads_conectar',
    'integracoes_meta_ads_sincronizar', 'integracoes_meta_ads_desconectar',
    'contatos_ignorados', 'contato_ignorado_remover',
    'atendimento_ia',
    'relatorios_assistente', 'relatorios_assistente_perguntar',
})

# Resumo financeiro (gráfico de faturamento do Dashboard + Financeiro) —
# só administrador, recepção e atendente (ver tem_acesso_dashboard() em
# permissions.py). O Dashboard em si (contadores de Leads) não entra mais
# aqui, ver _LEADS_ENDPOINTS logo abaixo.
_DASHBOARD_ENDPOINTS = frozenset({
    'dashboard_faturamento',
    'financeiro',
})

# Dashboard (na prática, um painel de Leads — contadores por status, leads
# recentes, indicadores de funil) e tela de Leads — administrador, recepção,
# atendente e marketing (ver tem_acesso_leads() em permissions.py). O
# gráfico de faturamento embutido no Dashboard tem seu próprio gate no
# template (perm.financeiro == 'full'), então marketing não vê receita ali.
_LEADS_ENDPOINTS = frozenset({
    'dashboard',
    'leads', 'lead_new', 'lead_detail', 'lead_convert', 'lead_delete',
    'lead_marcar_pessoal', 'lead_marcar_spam', 'lead_foto_serve',
})

# Relatórios > Campanhas (Meta Ads) — administrador e marketing (ver
# tem_acesso_campanhas() em permissions.py).
_CAMPANHAS_ENDPOINTS = frozenset({'campanhas'})

# Endpoints liberados pra qualquer perfil com financeiro_scope() == 'full'
# (hoje: administrador e recepção) — Contas a Pagar/Receber e Venda de
# Pacote são operação de balcão igual Comandas (que a recepção já acessa
# livremente, sem entrar nessa lista por não ter restrição nenhuma por
# endpoint), e Formas de Pagamento/Categorias Financeiras são cadastros de
# apoio a essas operações, no mesmo espírito do acesso a catálogo que a
# recepção já tem (Serviços, Produtos etc). Excluir uma conta a pagar/
# receber continua só pra administrador, em _ADMIN_ONLY_ENDPOINTS.
_FINANCEIRO_FULL_ENDPOINTS = frozenset({
    'contas_pagar', 'conta_pagar_baixa', 'conta_pagar_editar', 'conta_pagar_detalhe',
    'contas_receber', 'conta_receber_baixa', 'conta_receber_editar',
    'vendas_pacote', 'venda_pacote_nova', 'venda_pacote_detalhe',
    'venda_pacote_usar_sessao', 'venda_pacote_cancelar',
    'formas_pagamento', 'financeiro_categorias',
})


@admin_bp.before_request
def _check_perfil_acesso():
    """Bloqueia áreas administrativas para perfis não-administrador."""
    from flask_login import current_user
    from flask import abort

    if not current_user.is_authenticated:
        return
    if request.endpoint is None or not request.endpoint.startswith('admin.'):
        return

    view = request.endpoint.split('.', 1)[1]
    if view in _ADMIN_ONLY_ENDPOINTS:
        from .permissions import is_administrador
        if not is_administrador():
            abort(403)
    elif view in _DASHBOARD_ENDPOINTS:
        from .permissions import tem_acesso_dashboard
        if not tem_acesso_dashboard():
            abort(403)
    elif view in _LEADS_ENDPOINTS:
        from .permissions import tem_acesso_leads
        if not tem_acesso_leads():
            abort(403)
    elif view in _CAMPANHAS_ENDPOINTS:
        from .permissions import tem_acesso_campanhas
        if not tem_acesso_campanhas():
            abort(403)
    elif view in _FINANCEIRO_FULL_ENDPOINTS:
        from .permissions import financeiro_scope
        if financeiro_scope() != 'full':
            abort(403)
    elif view in _CATALOGO_ENDPOINTS:
        from .permissions import tem_acesso_catalogo
        if not tem_acesso_catalogo():
            abort(403)


@admin_bp.before_request
def _check_assinatura():
    """Redireciona para /billing/renovar se o trial/assinatura estiver vencido."""
    from flask_login import current_user
    from flask import redirect, url_for

    if not current_user.is_authenticated:
        return

    # saas_admin não tem empresa, pula
    if current_user.role == 'saas_admin':
        return

    if request.endpoint in _SKIP_SUBSCRIPTION_CHECK:
        return

    empresa = g.get('empresa')
    if not empresa:
        return

    if empresa.is_ativa():
        return  # trial válido ou plano pago dentro do prazo de vencimento

    # Assinatura paga vencida: marca como tal para refletir no painel do SaaS Admin
    try:
        from models import db, Assinatura
        assin = Assinatura.query.filter_by(empresa_id=empresa.id, status='ativa').first()
        if assin:
            assin.status = 'vencida'
            db.session.commit()
    except Exception:
        pass

    return redirect(url_for('billing.renovar'))


@admin_bp.context_processor
def _inject_empresa():
    """Disponibiliza 'empresa', 'setup_pendente' e 'theme_css' por tenant."""
    from .tenant import get_setting
    from themes import get_theme_css

    empresa = g.get('empresa')

    # Tema isolado por tenant — sobrescreve o global injetado por inject_globals
    try:
        theme_key = get_setting('active_theme', 'default')
        theme_css = get_theme_css(theme_key)
    except Exception:
        theme_css = ''

    setup_pendente = False
    profissionais_limite_atingido = False
    if empresa:
        try:
            from models import Profissional, Expediente, Servico
            eid = empresa.id
            n_profs_ativos = Profissional.query.filter_by(empresa_id=eid, ativo=True).count()
            setup_pendente = not all([
                n_profs_ativos > 0,
                Expediente.query.filter_by(empresa_id=eid).count() > 0,
                Servico.query.filter_by(empresa_id=eid, ativo=True).count() > 0,
            ])
            limite = empresa.limite_profissionais
            profissionais_limite_atingido = limite is not None and n_profs_ativos >= limite
        except Exception:
            pass

    from flask_login import current_user
    from .permissions import (agenda_scope, comissoes_scope, financeiro_scope, is_administrador,
                               tem_acesso_catalogo, bloqueios_pode_gerenciar, tem_acesso_dashboard,
                               tem_acesso_leads, tem_acesso_campanhas)
    if current_user.is_authenticated:
        perm = {'agenda': agenda_scope(), 'comissoes': comissoes_scope(),
                'financeiro': financeiro_scope(), 'admin': is_administrador(),
                'catalogo': tem_acesso_catalogo(), 'bloqueios': bloqueios_pode_gerenciar(),
                'dashboard': tem_acesso_leads(), 'leads': tem_acesso_leads(),
                'campanhas': tem_acesso_campanhas()}
    else:
        perm = {'agenda': 'own_ro', 'comissoes': 'none', 'financeiro': 'none', 'admin': False,
                'catalogo': False, 'bloqueios': False, 'dashboard': False, 'leads': False,
                'campanhas': False}

    # Central de Ajuda (ver admin/ajuda.py) — disponível em TODA tela do
    # admin, não só nas de /admin/ajuda: o botão "?" da topbar e os links
    # "Como funciona?" (help_link) de qualquer template dependem disso.
    ajuda_contextos = {}
    ajuda_relacionados_json = '[]'
    ajuda_atualizado_em = None
    if current_user.is_authenticated:
        try:
            import json
            from . import ajuda as _ajuda
            ajuda_contextos = _ajuda.contextos_por_id()
            relacionados_leve = [
                {'slug': rel['manual']['slug'], 'titulo': rel['manual']['titulo'],
                 'contextos': [{'secao': c['secao'], 'rotulo': c.get('rotulo')} for c in rel['contextos']]}
                for rel in _ajuda.manuais_relacionados(request.path)
            ]
            ajuda_relacionados_json = json.dumps(relacionados_leve)
            datas = [m['atualizado_em'] for m in _ajuda.listar_manuais() if m['atualizado_em']]
            if datas:
                ajuda_atualizado_em = max(datas).isoformat()
        except Exception:
            pass

    return {'empresa': empresa, 'setup_pendente': setup_pendente, 'theme_css': theme_css,
            'profissionais_limite_atingido': profissionais_limite_atingido, 'perm': perm,
            'ajuda_contextos': ajuda_contextos, 'ajuda_relacionados_json': ajuda_relacionados_json,
            'ajuda_atualizado_em': ajuda_atualizado_em}


from . import routes  # noqa: F401, E402
