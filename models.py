import re
from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime

db = SQLAlchemy()

LEAD_STATUSES = [
    ('novo',              'Novo'),
    ('cliente_existente', 'Cliente existente'),
    ('qualificado',       'Qualificado'),
    ('em_atendimento',    'Em atendimento'),
    ('convertido',        'Convertido'),
    ('perdido',           'Perdido'),
]

LEAD_SOURCES = [
    ('formulario',   'Formulário'),
    ('whatsapp',     'WhatsApp'),
    ('chat',         'Chat do Site'),
    ('manual',       'Manual'),
    ('whatsapp_meta','WhatsApp (auto)'),
    ('instagram',    'Instagram Direct'),
    ('messenger',    'Messenger'),
    ('site',         'Site do Cliente'),
]

META_CANAIS = [
    ('whatsapp',  'WhatsApp'),
    ('instagram', 'Instagram'),
    ('messenger', 'Messenger'),
]

META_CANAL_SOURCE = {
    'whatsapp':  'whatsapp_meta',
    'instagram': 'instagram',
    'messenger': 'messenger',
}

AGENDAMENTO_STATUS = [
    ('agendado',   'Agendado'),
    ('confirmado', 'Confirmado'),
    ('concluido',  'Concluído'),
    ('cancelado',  'Cancelado'),
    ('faltou',     'Faltou'),
]

PERFIL_ACESSO = [
    ('leitura',      'Leitura',       'Visualiza apenas sua própria agenda'),
    ('pessoal',      'Pessoal',       'Gerencia seus próprios agendamentos e comissões'),
    ('profissional', 'Profissional',  'Agenda própria, comissões e acesso limitado'),
    ('atendente',    'Atendente',     'Visualiza todos os agendamentos'),
    ('recepcao',     'Recepção',      'Todos os agendamentos e financeiro limitado'),
    ('marketing',    'Marketing',     'Acompanha leads, clientes e campanhas de marketing'),
    ('administrador','Administrador', 'Acesso completo ao sistema'),
]


class Empresa(db.Model):
    """Representa um tenant (salão/empresa) do SaaS."""
    __tablename__ = 'empresas'
    id            = db.Column(db.Integer, primary_key=True)
    nome          = db.Column(db.String(150), nullable=False)
    slug          = db.Column(db.String(80),  unique=True, nullable=False)
    plano         = db.Column(db.String(20),  default='trial')   # trial | free | basic | pro
    status        = db.Column(db.String(20),  default='ativa')   # ativa | suspensa | cancelada
    trial_ends_at = db.Column(db.Date,        nullable=True)
    telefone      = db.Column(db.String(20))
    email         = db.Column(db.String(120))
    website       = db.Column(db.String(250))  # site do cliente — informativo, usado na tela de Integrações
    whatsapp_automacao = db.Column(db.String(20))  # fallback manual — só usado quando não há IntegracaoMeta whatsapp conectada
    whatsapp_humano    = db.Column(db.String(20))  # nunca exibido publicamente; só enviado no handoff do bot
    atendimento_ia_ativo = db.Column(db.Boolean, default=False)  # menu de atendimento por IA no WhatsApp — plano PRO
    funil_qualificacao_rr_ativo = db.Column(db.Boolean, default=False)
    # Funil de qualificação de leads bespoke (renata_rosa_bot/) — exclusivo do
    # tenant slug='renatarosa', nunca checado isoladamente (ver renata_rosa_bot/gating.py).
    logo_url      = db.Column(db.String(250))
    logo_data     = db.Column(db.LargeBinary)
    logo_mime     = db.Column(db.String(50))
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def is_ativa(self):
        from datetime import date
        if self.status != 'ativa':
            return False
        if self.plano == 'trial':
            if self.trial_ends_at:
                return date.today() <= self.trial_ends_at
            return True
        assin = self.assinatura
        if assin and assin.proximo_vencimento:
            return date.today() <= assin.proximo_vencimento
        return True

    @property
    def plano_familia(self):
        """Slug do plano sem o sufixo de periodicidade (ex: 'pro-anual' -> 'pro')."""
        if not self.plano or self.plano == 'trial':
            return self.plano or 'trial'
        return self.plano[:-len('-anual')] if self.plano.endswith('-anual') else self.plano

    def tem_agendamento_online(self):
        """Página pública de agendamento é um recurso dos planos Avançado e Profissional."""
        return self.plano_familia in ('pro', 'black')

    def tem_atendimento_ia(self):
        """Menu de atendimento por IA no WhatsApp — recurso dos planos Avançado e
        Profissional (slugs 'pro'/'black' — mesmo critério de tem_agendamento_online),
        com toggle de ativação (`atendimento_ia_ativo`) que tanto o tenant quanto o
        saas_admin podem ligar/desligar."""
        return self.plano_familia in ('pro', 'black') and bool(self.atendimento_ia_ativo)

    def tem_assistente_relatorios_ia(self):
        """Assistente de Relatórios por IA — recurso dos planos Avançado e
        Profissional (slugs 'pro'/'black' — mesmo critério de tem_agendamento_online)."""
        return self.plano_familia in ('pro', 'black')

    @property
    def dias_trial_restantes(self):
        from datetime import date
        if self.plano == 'trial' and self.trial_ends_at:
            return max(0, (self.trial_ends_at - date.today()).days)
        return None

    def get_plano(self):
        """Linha de `Plano` contratada por esta empresa, ou None (trial/plano desconhecido)."""
        if not self.plano or self.plano == 'trial':
            return None
        return Plano.query.filter_by(slug=self.plano).first()

    @property
    def limite_profissionais(self):
        """Máximo de profissionais ativos permitido pelo plano. None = sem limite (trial)."""
        plano = self.get_plano()
        return plano.max_profissionais if plano else None

    @staticmethod
    def _normalizar_whatsapp(numero):
        """BR-first, mesma convenção implícita do resto do app (templates/admin/clientes.html
        e outros já hardcodam prefixo '55' na hora de montar o link wa.me): números com até
        11 dígitos (DDD+número, sem DDI) recebem '55'; números mais longos (ex:
        display_phone_number da Meta, que já vem com DDI) são mantidos como estão."""
        digitos = re.sub(r'\D', '', numero or '')
        if not digitos:
            return None
        return digitos if len(digitos) > 11 else f'55{digitos}'

    def whatsapp_automacao_resolvido(self):
        """Prioriza a IntegracaoMeta de whatsapp conectada; cai pro campo manual
        quando não há integração (ou está sem numero_whatsapp)."""
        for integ in self.integracoes_meta:
            if integ.canal == 'whatsapp' and integ.status == 'conectado' and integ.numero_whatsapp:
                return self._normalizar_whatsapp(integ.numero_whatsapp)
        return self._normalizar_whatsapp(self.whatsapp_automacao)

    def whatsapp_humano_resolvido(self):
        return self._normalizar_whatsapp(self.whatsapp_humano)


class Plano(db.Model):
    """Plano de assinatura disponível no SaaS."""
    __tablename__ = 'planos'
    id                  = db.Column(db.Integer, primary_key=True)
    slug                = db.Column(db.String(20), unique=True, nullable=False)  # identificador único do plano
    nome                = db.Column(db.String(50), nullable=False)
    preco_mensal        = db.Column(db.Numeric(10, 2))  # legado, não usado — ver `preco`
    preco_anual_mensal  = db.Column(db.Numeric(10, 2))  # legado, não usado — ver `preco`
    max_profissionais   = db.Column(db.Integer, default=1)
    max_wa_mes          = db.Column(db.Integer, default=0)
    max_simultaneos     = db.Column(db.Integer, default=2)
    tem_relatorios      = db.Column(db.Boolean, default=True)
    stripe_price_mensal = db.Column(db.String(100))  # legado, não usado — ver `stripe_price_id`
    stripe_price_anual  = db.Column(db.String(100))  # legado, não usado — ver `stripe_price_id`
    ordem               = db.Column(db.Integer, default=0)
    ativo               = db.Column(db.Boolean, default=True)

    tipo                = db.Column(db.String(10), default='mensal')  # mensal|anual — cada linha é um plano independente
    preco               = db.Column(db.Numeric(10, 2))  # preço da linha (mensal: cobrança cheia; anual: equivalente mensal)
    stripe_price_id     = db.Column(db.String(100))
    destaque            = db.Column(db.Boolean, default=False)  # exibido como "Mais popular"

    @property
    def preco_anual_total(self):
        from decimal import Decimal
        if self.tipo != 'anual':
            return None
        return (self.preco or Decimal('0')) * 12


class PlanoItem(db.Model):
    """Item incluso exibido na listagem de um plano (ex: 'Link com seu logo')."""
    __tablename__ = 'plano_itens'
    id       = db.Column(db.Integer, primary_key=True)
    plano_id = db.Column(db.Integer, db.ForeignKey('planos.id'), nullable=False)
    texto    = db.Column(db.String(200), nullable=False)
    ordem    = db.Column(db.Integer, default=0)

    plano = db.relationship('Plano', backref=db.backref(
        'itens', order_by='PlanoItem.ordem', cascade='all, delete-orphan'))


class Assinatura(db.Model):
    """Assinatura ativa (ou histórica) de uma empresa."""
    __tablename__ = 'assinaturas'
    id                     = db.Column(db.Integer, primary_key=True)
    empresa_id             = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    plano_id               = db.Column(db.Integer, db.ForeignKey('planos.id'), nullable=False)
    status                 = db.Column(db.String(20), default='trial')  # trial|ativa|vencida|cancelada
    periodo                = db.Column(db.String(10), default='mensal')  # mensal|anual
    provider               = db.Column(db.String(20), default='stripe')  # stripe|infinitepay
    stripe_subscription_id = db.Column(db.String(100))
    stripe_customer_id     = db.Column(db.String(100))
    proximo_vencimento     = db.Column(db.Date)
    created_at             = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at             = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    empresa                = db.relationship('Empresa', backref=db.backref('assinatura', uselist=False))
    plano                  = db.relationship('Plano')


class CobrancaInfinitePay(db.Model):
    """Cobrança avulsa gerada via Checkout Integrado da InfinitePay (assinatura nova ou renovação)."""
    __tablename__ = 'cobrancas_infinitepay'
    id              = db.Column(db.Integer, primary_key=True)
    empresa_id      = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    plano_id        = db.Column(db.Integer, db.ForeignKey('planos.id'), nullable=False)
    order_nsu       = db.Column(db.String(64), unique=True, nullable=False)
    checkout_url    = db.Column(db.Text)
    valor_centavos  = db.Column(db.Integer)
    status          = db.Column(db.String(20), default='pendente')  # pendente|paga|expirada
    invoice_slug    = db.Column(db.String(100))
    transaction_nsu = db.Column(db.String(100))
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    paid_at         = db.Column(db.DateTime)
    empresa         = db.relationship('Empresa')
    plano           = db.relationship('Plano')


class IntegracaoMeta(db.Model):
    """Conexão de uma empresa com um canal da Meta (WhatsApp/Instagram/Messenger) para captura automática de leads."""
    __tablename__ = 'integracoes_meta'
    id                    = db.Column(db.Integer, primary_key=True)
    empresa_id            = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    canal                 = db.Column(db.String(20), nullable=False)  # whatsapp|instagram|messenger
    identificador_externo = db.Column(db.String(100), nullable=False)  # phone_number_id | page_id
    nome_conta            = db.Column(db.String(150))
    numero_whatsapp       = db.Column(db.String(30))  # display_phone_number da Meta (só canal='whatsapp'); nome_conta é o nome do negócio, não o número
    access_token_enc      = db.Column(db.Text, nullable=False)
    status                = db.Column(db.String(20), default='conectado')  # conectado|erro|desconectado
    conectado_em          = db.Column(db.DateTime, default=datetime.utcnow)
    conectado_por_user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    empresa               = db.relationship('Empresa', backref='integracoes_meta')

    # WhatsApp Business Account id — só canal='whatsapp'; necessário pra
    # submeter/editar Message Template via Business Management API (o
    # phone_number_id em identificador_externo não serve pra isso).
    waba_id                         = db.Column(db.String(100))
    confirmacao_template_texto      = db.Column(db.Text)       # texto com {nome}/{empresa}/{data}/{hora}/{servico}
    confirmacao_template_params     = db.Column(db.Text)       # JSON: ["nome","empresa",...] na ordem de aparição no texto
    confirmacao_template_meta_id    = db.Column(db.String(50)) # id devolvido pela Meta na criação do template
    confirmacao_template_status     = db.Column(db.String(20)) # None|pendente|aprovado|rejeitado
    confirmacao_template_motivo     = db.Column(db.Text)       # rejected_reason da Meta, se houver
    confirmacao_template_enviado_em = db.Column(db.DateTime)

    __table_args__ = (db.UniqueConstraint('canal', 'identificador_externo', name='uq_integracao_canal_ext'),)

    def canal_label(self):
        return dict(META_CANAIS).get(self.canal, self.canal)


MOTIVOS_IGNORADO = [('pessoal', 'Contato pessoal'), ('spam', 'Spam')]


class ContatoIgnorado(db.Model):
    """Contato de Instagram/Messenger/WhatsApp marcado como pessoal ou spam —
    mensagens futuras dessa pessoa não geram Lead nem disparam a automação de coleta."""
    __tablename__ = 'contatos_ignorados'
    id                 = db.Column(db.Integer, primary_key=True)
    empresa_id         = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    canal              = db.Column(db.String(20), nullable=False)
    external_thread_id = db.Column(db.String(100), nullable=False)
    motivo             = db.Column(db.String(20), nullable=False, default='pessoal')
    criado_em          = db.Column(db.DateTime, default=datetime.utcnow)
    criado_por_user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    empresa            = db.relationship('Empresa')

    __table_args__ = (db.UniqueConstraint('empresa_id', 'canal', 'external_thread_id', name='uq_contato_ignorado'),)

    def canal_label(self):
        return dict(META_CANAIS).get(self.canal, self.canal)

    def motivo_label(self):
        return dict(MOTIVOS_IGNORADO).get(self.motivo, self.motivo)


class IntegracaoMetaAds(db.Model):
    """Conexão de uma empresa com uma conta de anúncios da Meta (ads_read),
    separada de IntegracaoMeta porque não é um canal de mensagens — não entra
    em META_CANAIS nem no roteamento do webhook."""
    __tablename__ = 'integracoes_meta_ads'
    id                     = db.Column(db.Integer, primary_key=True)
    empresa_id             = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    ad_account_id          = db.Column(db.String(30), nullable=False)  # ex: 'act_123456'
    nome_conta             = db.Column(db.String(150))
    access_token_enc       = db.Column(db.Text, nullable=False)
    status                 = db.Column(db.String(20), default='conectado')  # conectado|erro|desconectado
    conectado_em           = db.Column(db.DateTime, default=datetime.utcnow)
    conectado_por_user_id  = db.Column(db.Integer, db.ForeignKey('users.id'))
    ultima_sincronizacao   = db.Column(db.DateTime)
    empresa                = db.relationship('Empresa')

    __table_args__ = (db.UniqueConstraint('ad_account_id', name='uq_integracao_ads_conta'),)


class AnuncioMeta(db.Model):
    """Cache local de nome/campanha de cada anúncio — resolvido a partir da
    própria resposta da Insights API (campaign_name/ad_name vêm de graça
    junto com o gasto, sem chamada extra a /campaigns ou /ads)."""
    __tablename__ = 'anuncios_meta'
    id             = db.Column(db.Integer, primary_key=True)
    empresa_id     = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    ad_id          = db.Column(db.String(50), nullable=False)
    nome           = db.Column(db.String(200))
    campanha_id    = db.Column(db.String(50))
    campanha_nome  = db.Column(db.String(200))
    atualizado_em  = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint('empresa_id', 'ad_id', name='uq_anuncio_meta'),)


class InsightDiarioAnuncio(db.Model):
    """Gasto/impressões/cliques por anúncio por dia — granularidade diária
    (é o que a Insights API já devolve com time_increment=1) pra permitir
    relatório filtrado por período, no mesmo padrão de Financeiro/Comissões."""
    __tablename__ = 'insights_diarios_anuncio'
    id          = db.Column(db.Integer, primary_key=True)
    anuncio_id  = db.Column(db.Integer, db.ForeignKey('anuncios_meta.id'), nullable=False)
    data        = db.Column(db.Date, nullable=False)
    gasto       = db.Column(db.Numeric(10, 2), default=0)
    impressoes  = db.Column(db.Integer, default=0)
    cliques     = db.Column(db.Integer, default=0)

    anuncio = db.relationship('AnuncioMeta', backref='insights')

    __table_args__ = (db.UniqueConstraint('anuncio_id', 'data', name='uq_insight_anuncio_data'),)


ROLES = [
    ('saas_admin',    'SaaS Admin'),
    ('empresa_admin', 'Administrador'),
    ('recepcionista', 'Recepcionista'),
    ('profissional',  'Profissional'),
]


class User(db.Model, UserMixin):
    __tablename__ = 'users'
    id            = db.Column(db.Integer, primary_key=True)
    empresa_id    = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    name          = db.Column(db.String(100), nullable=False)
    username      = db.Column(db.String(50),  unique=True, nullable=False)
    email         = db.Column(db.String(120), unique=True, nullable=False)
    phone         = db.Column(db.String(20))
    cpf           = db.Column(db.String(14))  # opcional — não usado no login (login é só por e-mail)
    password_hash = db.Column(db.String(256))
    is_active     = db.Column(db.Boolean, default=True)
    is_admin      = db.Column(db.Boolean, default=False)
    # saas_admin | empresa_admin | recepcionista | profissional
    role          = db.Column(db.String(20), default='empresa_admin')
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)

    empresa       = db.relationship('Empresa', backref='users', foreign_keys=[empresa_id])

    profissional_id = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=True)
    profissional     = db.relationship('Profissional', backref=db.backref('user', uselist=False))

    # Ordem pessoal das colunas de profissionais na agenda (JSON: lista de
    # ids), só pra este usuário — cada um organiza do seu jeito.
    agenda_ordem_profissionais = db.Column(db.Text)

    # Filtro da agenda no mobile (JSON: {"tipo": "dia"|"semana"|"listagem",
    # "profissional_ids": [ids], "profissional_atual_id": id|None}), lembrado
    # entre acessos — lista vazia de profissional_ids significa "todos";
    # profissional_atual_id é o último profissional individual selecionado
    # nas visões Dia/Semana/Grade (serve de fallback quando quem está logado
    # não é ela mesma uma profissional — nesse caso o JS sempre prioriza
    # current_user.profissional_id, ver agmEscolherProfInicial).
    agenda_filtro_mobile = db.Column(db.Text)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return bool(self.password_hash) and check_password_hash(self.password_hash, password)

    def has_role(self, *roles):
        return self.role in roles


class PasswordResetToken(db.Model):
    __tablename__ = 'password_reset_tokens'
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    token      = db.Column(db.String(64), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    used       = db.Column(db.Boolean, default=False)

    user = db.relationship('User')

    def is_valid(self):
        return not self.used and self.expires_at > datetime.utcnow()


class Lead(db.Model):
    __tablename__ = 'leads'
    id                 = db.Column(db.Integer, primary_key=True)
    name               = db.Column(db.String(100))
    phone              = db.Column(db.String(20), nullable=True)
    email              = db.Column(db.String(120))
    source             = db.Column(db.String(20),  default='manual')
    service            = db.Column(db.String(150))
    message            = db.Column(db.Text)
    status             = db.Column(db.String(20),  default='novo')
    notes              = db.Column(db.Text)
    unit               = db.Column(db.String(30))
    created_at         = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at         = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    empresa_id         = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    external_thread_id = db.Column(db.String(100))
    integracao_id      = db.Column(db.Integer, db.ForeignKey('integracoes_meta.id'), nullable=True)
    aguardando_contato = db.Column(db.Boolean, default=False)
    contato_etapa      = db.Column(db.String(20), nullable=True)
    # messenger/instagram (requer aguardando_contato=True): 'servico'|'telefone'|'tudo'
    # whatsapp: 'wa_menu'|'transferido'|None
    ad_id              = db.Column(db.String(50))   # referral.ad_id da Meta — casa com AnuncioMeta.ad_id quando sincronizado
    ad_title           = db.Column(db.String(200))  # snapshot do título do anúncio no momento do clique

    integracao = db.relationship('IntegracaoMeta')

    def status_label(self):
        return dict(LEAD_STATUSES).get(self.status, self.status)

    def source_label(self):
        return dict(LEAD_SOURCES).get(self.source, self.source)


class Setting(db.Model):
    __tablename__ = 'settings'
    id         = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    key        = db.Column(db.String(50), nullable=False)
    value      = db.Column(db.String(200))
    __table_args__ = (
        db.UniqueConstraint('empresa_id', 'key', name='uq_setting_empresa_key'),
    )


class PageView(db.Model):
    __tablename__ = 'page_views'
    id         = db.Column(db.Integer, primary_key=True)
    ip_hash    = db.Column(db.String(16))
    referrer   = db.Column(db.String(200))
    device     = db.Column(db.String(10))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AnamneseCapilar(db.Model):
    __tablename__ = 'anamnese_capilar'
    id                     = db.Column(db.Integer, primary_key=True)
    cliente_id             = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False, unique=True)
    tipo                   = db.Column(db.String(80))
    caracteristica         = db.Column(db.String(80))
    pigmentacao            = db.Column(db.String(80))
    tipo_cabelo            = db.Column(db.String(80))
    comprimento            = db.Column(db.String(100))
    elasticidade           = db.Column(db.String(100))
    porosidade             = db.Column(db.String(100))
    volume                 = db.Column(db.String(100))
    espessura_fio          = db.Column(db.String(100))
    resistencia            = db.Column(db.String(100))
    condicao               = db.Column(db.Text)
    obs_condicao           = db.Column(db.Text)
    patologia              = db.Column(db.Text)
    obs_patologia          = db.Column(db.Text)
    tempo_surgiu           = db.Column(db.String(100))
    toma_medicamento       = db.Column(db.String(200))
    procurou_medico        = db.Column(db.String(3))
    diagnostico            = db.Column(db.String(200))
    antecedentes_alergicos = db.Column(db.Text)
    obs_antecedentes       = db.Column(db.Text)
    tratamentos_atuais     = db.Column(db.Text)
    medicamentos_3meses    = db.Column(db.Text)
    updated_at             = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    cliente                = db.relationship('Cliente', backref=db.backref('anamnese_capilar', uselist=False))


servico_profissionais = db.Table(
    'servico_profissionais',
    db.Column('servico_id',      db.Integer, db.ForeignKey('servicos.id'),      primary_key=True),
    db.Column('profissional_id', db.Integer, db.ForeignKey('profissionais.id'), primary_key=True),
)

profissional_categorias = db.Table(
    'profissional_categorias',
    db.Column('profissional_id', db.Integer, db.ForeignKey('profissionais.id'), primary_key=True),
    db.Column('categoria_id',    db.Integer, db.ForeignKey('categorias.id'),    primary_key=True),
)


class Categoria(db.Model):
    __tablename__ = 'categorias'
    id         = db.Column(db.Integer, primary_key=True)
    nome       = db.Column(db.String(100), nullable=False)
    descricao  = db.Column(db.String(200))
    ativo      = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)


class CategoriaProduto(db.Model):
    __tablename__ = 'categorias_produtos'
    id         = db.Column(db.Integer, primary_key=True)
    nome       = db.Column(db.String(100), nullable=False)
    descricao  = db.Column(db.String(200))
    ativo      = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)


class CategoriaFinanceira(db.Model):
    """Categoria de Contas a Pagar/Receber — mesma lista usada nos dois,
    como no Gendo (ex: Aluguel, Fornecedores, Serviços, Vendas...)."""
    __tablename__ = 'categorias_financeiras'
    id         = db.Column(db.Integer, primary_key=True)
    nome       = db.Column(db.String(100), nullable=False)
    descricao  = db.Column(db.String(200))
    ativo      = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)


class Produto(db.Model):
    __tablename__ = 'produtos'
    id              = db.Column(db.Integer, primary_key=True)
    nome            = db.Column(db.String(150), nullable=False)
    descricao       = db.Column(db.String(500))
    imagem_url      = db.Column(db.String(300))
    codigo_barras   = db.Column(db.String(50))
    categoria_id    = db.Column(db.Integer, db.ForeignKey('categorias_produtos.id'), nullable=True)
    preco           = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    preco_custo     = db.Column(db.Numeric(10, 2), nullable=True)
    comissao_valor  = db.Column(db.Numeric(10, 2), nullable=True)
    comissao_tipo   = db.Column(db.String(1), default='%')
    unidade_medida  = db.Column(db.String(10), default='un')
    estoque         = db.Column(db.Numeric(10, 2), default=0)
    ativo           = db.Column(db.Boolean, default=True)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    empresa_id      = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    categoria       = db.relationship('CategoriaProduto', backref='produtos')


class Unidade(db.Model):
    __tablename__ = 'unidades'
    id         = db.Column(db.Integer, primary_key=True)
    nome       = db.Column(db.String(100), nullable=False)
    cidade     = db.Column(db.String(80))
    estado     = db.Column(db.String(2))
    telefone   = db.Column(db.String(20))
    ativo      = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    street_view_url = db.Column(db.String(500), nullable=True)  # link do Google Street View do espaço

    def label(self):
        # Quando a unidade já se chama como a cidade (ex: nome="São José dos
        # Campos", cidade="São José dos Campos"), repetir os dois só duplica
        # a informação ("São José dos Campos — São José dos Campos/SP") —
        # nesse caso mostra só nome e estado.
        if self.cidade and self.estado:
            if self.nome.strip().casefold() == self.cidade.strip().casefold():
                return f'{self.nome} — {self.estado}'
            return f'{self.nome} — {self.cidade}/{self.estado}'
        return self.nome


_AVATAR_PALETTE = [
    '#c9a97a', '#6b9bd1', '#e08e79', '#7fb88f',
    '#b07cc6', '#d4a24c', '#5ca8a8', '#d17a9e',
]


class Profissional(db.Model):
    __tablename__ = 'profissionais'
    id                  = db.Column(db.Integer, primary_key=True)
    nome                = db.Column(db.String(100), nullable=False)
    email               = db.Column(db.String(120))
    telefone            = db.Column(db.String(20))
    cargo               = db.Column(db.String(80))
    obs                 = db.Column(db.Text)
    perfil_acesso       = db.Column(db.String(20), default='profissional')
    agendamento_online  = db.Column(db.Boolean, default=True)
    agendamentos_simult = db.Column(db.Boolean, default=False)
    tem_agenda          = db.Column(db.Boolean, default=True)  # False = não aparece como coluna na Agenda
    unidade_id          = db.Column(db.Integer, db.ForeignKey('unidades.id'), nullable=True)
    expediente_id       = db.Column(db.Integer, db.ForeignKey('expedientes.id'), nullable=True)
    # categoria_id mantido para compatibilidade com coluna existente no banco
    categoria_id = db.Column(db.Integer, db.ForeignKey('categorias.id'))
    ativo        = db.Column(db.Boolean, default=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id   = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    # Foto do profissional — guardada no banco (não no disco: em produção o
    # filesystem é efêmero e some a cada deploy), mesmo padrão de Empresa.logo_data.
    foto_data    = db.Column(db.LargeBinary)
    foto_mime    = db.Column(db.String(50))
    unidade      = db.relationship('Unidade',      backref='profissionais')
    expediente   = db.relationship('Expediente',   backref='profissionais_vinculados',
                                   foreign_keys=[expediente_id])
    # relação legada (coluna única) — backref renomeado para não conflitar
    _categoria_legado = db.relationship('Categoria', foreign_keys=[categoria_id],
                                        backref='profissionais_legado')
    # relação M2M — backref 'profissionais' em Categoria
    categorias   = db.relationship('Categoria', secondary='profissional_categorias',
                                   backref='profissionais')

    def avatar_cor(self):
        """Cor de fundo do avatar-fallback (sem foto) — determinística por
        profissional (mesma pessoa sempre com a mesma cor, mas a escolha em
        si é arbitrária/"aleatória" entre o cadastro de cada profissional)."""
        return _AVATAR_PALETTE[(self.id or 0) % len(_AVATAR_PALETTE)]

    def avatar_iniciais(self):
        partes = (self.nome or '').strip().split()
        if not partes:
            return '?'
        if len(partes) == 1:
            return partes[0][0].upper()
        return (partes[0][0] + partes[-1][0]).upper()


class Servico(db.Model):
    __tablename__ = 'servicos'
    id                       = db.Column(db.Integer, primary_key=True)
    nome                     = db.Column(db.String(150), nullable=False)
    descricao                = db.Column(db.String(500))
    imagem_url               = db.Column(db.String(300))
    preco                    = db.Column(db.Numeric(10, 2))
    duracao_horas            = db.Column(db.Integer,  default=1)
    duracao_minutos          = db.Column(db.Integer,  default=0)
    comissao_valor           = db.Column(db.Numeric(10, 2))
    comissao_tipo            = db.Column(db.String(1), default='%')
    recorrencia_dias         = db.Column(db.Integer,  default=0)
    categoria_id             = db.Column(db.Integer,  db.ForeignKey('categorias.id'))
    exibir_preco_online      = db.Column(db.Boolean,  default=False)
    agendamentos_simult      = db.Column(db.Boolean,  default=False)
    restricao_horario        = db.Column(db.String(20), default='sempre')
    ativo                    = db.Column(db.Boolean,  default=True)
    created_at               = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at               = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    empresa_id               = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    categoria                = db.relationship('Categoria', backref='servicos')
    profissionais_adicionais = db.relationship('Profissional', secondary=servico_profissionais,
                                               backref='servicos_adicionais')

agendamento_servicos = db.Table(
    'agendamento_servicos',
    db.Column('agendamento_id', db.Integer, db.ForeignKey('agendamentos.id'), primary_key=True),
    db.Column('servico_id',     db.Integer, db.ForeignKey('servicos.id'),     primary_key=True),
    db.Column('ordem',          db.Integer, default=0),
)


class Agendamento(db.Model):
    __tablename__ = 'agendamentos'
    id              = db.Column(db.Integer, primary_key=True)
    nome_cliente    = db.Column(db.String(100), nullable=False)
    telefone        = db.Column(db.String(20))
    cliente_id      = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)
    profissional_id = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=False)
    servico_id      = db.Column(db.Integer, db.ForeignKey('servicos.id'), nullable=True)
    unidade_id      = db.Column(db.Integer, db.ForeignKey('unidades.id'), nullable=True)
    data            = db.Column(db.Date, nullable=False)
    hora_inicio     = db.Column(db.Time, nullable=False)
    duracao_min     = db.Column(db.Integer, default=60)
    status          = db.Column(db.String(20), default='agendado')
    observacoes     = db.Column(db.Text)
    como_conheceu   = db.Column(db.String(100))
    lembrete_wa      = db.Column(db.Boolean, default=True)
    lembrete_enviado = db.Column(db.Boolean, default=False)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id       = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)

    venda_pacote_item_id = db.Column(db.Integer, db.ForeignKey('venda_pacote_itens.id'), nullable=True)

    cliente           = db.relationship('Cliente',          backref='agendamentos')
    profissional      = db.relationship('Profissional',     backref='agendamentos')
    servico           = db.relationship('Servico',          backref='agendamentos')
    unidade           = db.relationship('Unidade',          backref='agendamentos')
    venda_pacote_item = db.relationship('VendaPacoteItem',  backref='agendamentos_sessao', foreign_keys=[venda_pacote_item_id])
    servicos_lista    = db.relationship('Servico', secondary=agendamento_servicos,
                                        backref='agendamentos_lista')

    @property
    def hora_fim(self):
        from datetime import timedelta
        dt = datetime.combine(self.data, self.hora_inicio)
        return (dt + timedelta(minutes=self.duracao_min)).time()


class AgendamentoHistorico(db.Model):
    """Registro de quem criou/editou/excluiu um agendamento ou mudou seu
    status — qualquer perfil pode mexer na agenda de qualquer profissional
    (ver agenda_scope() em admin/permissions.py), então este histórico é o
    jeito de rastrear quem fez cada alteração. `agendamento_id` não é FK
    (sem ON DELETE CASCADE) de propósito: o registro de exclusão precisa
    sobreviver ao próprio agendamento sumir da tabela `agendamentos`;
    `cliente_nome`/`usuario_nome` são fotografias do nome no momento da
    ação, pra continuar legível mesmo que o agendamento seja excluído ou o
    usuário/profissional seja removido depois."""
    __tablename__ = 'agendamento_historicos'
    id             = db.Column(db.Integer, primary_key=True)
    empresa_id     = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    agendamento_id = db.Column(db.Integer, nullable=False)
    cliente_nome   = db.Column(db.String(100))
    data_agendamento = db.Column(db.Date, nullable=True)
    acao           = db.Column(db.String(20), nullable=False)  # criado | editado | excluido | status
    descricao      = db.Column(db.Text)
    usuario_id     = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    usuario_nome   = db.Column(db.String(100))
    criado_em      = db.Column(db.DateTime, default=datetime.utcnow)


class BloqueioAgenda(db.Model):
    __tablename__ = 'bloqueios_agenda'
    id              = db.Column(db.Integer, primary_key=True)
    profissional_id = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=True)
    data_inicio     = db.Column(db.Date, nullable=False)
    hora_inicio     = db.Column(db.Time, nullable=True)
    data_fim        = db.Column(db.Date, nullable=False)
    hora_fim        = db.Column(db.Time, nullable=True)
    dia_inteiro     = db.Column(db.Boolean, default=False)
    recorrente_diario = db.Column(db.Boolean, default=False)
    # Só usado quando recorrente_diario=True: dias da semana em que o
    # bloqueio vale (string tipo "2,4" = Terça e Quinta — mesma convenção de
    # DIAS_SEMANA, 0=domingo..6=sábado). NULL/vazio = todos os dias — assim
    # bloqueios criados antes dessa coluna existir continuam valendo todo
    # santo dia, sem precisar de migração de dado nenhuma.
    dias_semana     = db.Column(db.String(20), nullable=True)
    motivo          = db.Column(db.String(200))
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id      = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    profissional    = db.relationship('Profissional', backref='bloqueios')


class EscalaProfissionalUnidade(db.Model):
    __tablename__ = 'escalas_profissional_unidade'
    id              = db.Column(db.Integer, primary_key=True)
    profissional_id = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=False)
    unidade_id      = db.Column(db.Integer, db.ForeignKey('unidades.id'), nullable=False)
    data_inicio     = db.Column(db.Date, nullable=False)
    data_fim        = db.Column(db.Date, nullable=False)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    profissional    = db.relationship('Profissional', backref='escalas')
    unidade         = db.relationship('Unidade', backref='escalas')


class ComissaoProfissional(db.Model):
    __tablename__ = 'comissoes_profissionais'
    id              = db.Column(db.Integer, primary_key=True)
    profissional_id = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=False)
    servico_id      = db.Column(db.Integer, db.ForeignKey('servicos.id'), nullable=False)
    comissao_valor  = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    comissao_tipo   = db.Column(db.String(1), default='%')
    profissional    = db.relationship('Profissional', backref='comissoes_custom')
    servico         = db.relationship('Servico', backref='comissoes_prof')
    __table_args__  = (
        db.UniqueConstraint('profissional_id', 'servico_id', name='uq_com_prof_svc'),
    )


DIAS_SEMANA = [
    (0, 'Domingo'), (1, 'Segunda-feira'), (2, 'Terça-feira'),
    (3, 'Quarta-feira'), (4, 'Quinta-feira'), (5, 'Sexta-feira'), (6, 'Sábado'),
]

DIAS_SEMANA_ABREV = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb']


class Expediente(db.Model):
    __tablename__ = 'expedientes'
    id         = db.Column(db.Integer, primary_key=True)
    nome       = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    dias       = db.relationship('ExpedienteDia', backref='expediente',
                                  cascade='all, delete-orphan')

    @property
    def dias_ativos(self):
        return sorted(self.dias, key=lambda d: d.dia_semana)


class ExpedienteDia(db.Model):
    __tablename__ = 'expediente_dias'
    __table_args__ = (db.UniqueConstraint('expediente_id', 'dia_semana', name='uq_expdia'),)
    id            = db.Column(db.Integer, primary_key=True)
    expediente_id = db.Column(db.Integer, db.ForeignKey('expedientes.id'), nullable=False)
    dia_semana    = db.Column(db.Integer, nullable=False)  # 0=dom..6=sáb
    hora_inicio   = db.Column(db.Time, nullable=False)
    hora_fim      = db.Column(db.Time, nullable=False)
    almoco_inicio = db.Column(db.Time)
    almoco_fim    = db.Column(db.Time)


FORMA_PAGAMENTO = [
    ('dinheiro',       'Dinheiro'),
    ('pix',            'PIX'),
    ('cartao_debito',  'Cartão de Débito'),
    ('cartao_credito', 'Cartão de Crédito'),
    ('transferencia',  'Transferência'),
    ('saldo_cliente',  'Saldo do cliente'),
]


class FormaPagamento(db.Model):
    """Configuração de taxas por forma de pagamento (código em FORMA_PAGAMENTO)."""
    __tablename__ = 'formas_pagamento'
    id                   = db.Column(db.Integer, primary_key=True)
    empresa_id           = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    codigo               = db.Column(db.String(20), nullable=False)
    observacao           = db.Column(db.String(250))
    taxa_administracao   = db.Column(db.Numeric(8, 5), default=0)
    taxa_fixa            = db.Column(db.Numeric(10, 2), default=0)
    impostos             = db.Column(db.Numeric(8, 5), default=0)
    juros_antecipacao    = db.Column(db.Numeric(8, 5), default=0)
    prazo_liberacao      = db.Column(db.Integer, default=0)
    permite_parcelamento = db.Column(db.Boolean, default=True)
    max_parcelas         = db.Column(db.Integer, default=1)
    liberacao_automatica = db.Column(db.Boolean, default=False)
    descontar_taxas      = db.Column(db.Boolean, default=False)
    controle_caixa       = db.Column(db.Boolean, default=False)
    ativo                = db.Column(db.Boolean, default=True)
    created_at           = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at           = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('empresa_id', 'codigo', name='uq_forma_pag_empresa_codigo'),
    )

    @property
    def nome(self):
        return dict(FORMA_PAGAMENTO).get(self.codigo, self.codigo)


class Comanda(db.Model):
    __tablename__ = 'comandas'
    __table_args__ = (
        db.UniqueConstraint('empresa_id', 'codigo', name='uq_comanda_empresa_codigo'),
    )
    id              = db.Column(db.Integer, primary_key=True)
    codigo          = db.Column(db.Integer, nullable=False)
    data            = db.Column(db.Date, nullable=False)
    cliente_id      = db.Column(db.Integer, db.ForeignKey('clientes.id'),      nullable=True)
    nome_cliente    = db.Column(db.String(100))
    agendamento_id  = db.Column(db.Integer, db.ForeignKey('agendamentos.id'),  nullable=True, unique=True)
    profissional_id = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=True)
    unidade_id      = db.Column(db.Integer, db.ForeignKey('unidades.id'),      nullable=True)
    desconto        = db.Column(db.Numeric(10, 2), default=0)
    observacoes     = db.Column(db.Text)
    status          = db.Column(db.String(10), default='aberta')
    saldo_ajustado  = db.Column(db.Numeric(10, 2), nullable=True)  # valor transferido ao saldo do cliente no fechamento
    # Cashback — ver CashbackCliente. cashback_gerar(_percentual): esta
    # comanda concede X% de cashback à cliente ao fechar. cashback_usar_*:
    # snapshot do que foi resgatado do saldo acumulado da cliente nesta
    # comanda (desconta do valor cobrado, ver saldo abaixo).
    cashback_gerar            = db.Column(db.Boolean, default=False)
    cashback_gerar_percentual = db.Column(db.Numeric(5, 2), nullable=True)
    cashback_usar_percentual  = db.Column(db.Numeric(5, 2), nullable=True)
    cashback_usar_valor       = db.Column(db.Numeric(10, 2), nullable=True)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    empresa_id      = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)

    cliente      = db.relationship('Cliente',      backref='comandas')
    agendamento  = db.relationship('Agendamento',  backref=db.backref('comanda', uselist=False))
    profissional = db.relationship('Profissional', backref='comandas')
    unidade      = db.relationship('Unidade',      backref='comandas')
    itens        = db.relationship('ComandaItem',      backref='comanda', cascade='all, delete-orphan')
    pagamentos   = db.relationship('PagamentoComanda', backref='comanda', cascade='all, delete-orphan')

    @property
    def valor_total(self):
        from decimal import Decimal
        return sum((i.valor or 0) * (i.quantidade or 1) for i in self.itens) or Decimal('0')

    @property
    def valor_pago(self):
        from decimal import Decimal
        return sum(p.valor or 0 for p in self.pagamentos) or Decimal('0')

    @property
    def saldo(self):
        return self.valor_total - (self.desconto or 0) - (self.cashback_usar_valor or 0) - self.valor_pago


class CashbackCliente(db.Model):
    """Uma linha por comanda que concedeu cashback a uma cliente — nunca um
    saldo único acumulado, porque cada linha tem sua própria validade de 30
    dias corridos (criado_em = data da comanda geradora). O saldo "disponível" da
    cliente (ver Cliente.cashback_percentual_disponivel) é sempre a soma
    das linhas com usado=False e data_expiracao ainda não vencida — uma
    linha some da soma sozinha ao vencer ou ao ser usada, sem precisar de
    nenhum job agendado de expiração.

    Resgate (usar): quando uma comanda aplica o cashback acumulado da
    cliente como desconto, TODAS as linhas então disponíveis são marcadas
    usado=True com comanda_uso_id apontando pra essa comanda — tudo ou
    nada, igual ao botão único "Aplicar cashback" da tela. Reabrir ou
    excluir essa comanda desfaz (usado=False, comanda_uso_id=None)."""
    __tablename__ = 'cashback_clientes'
    id                 = db.Column(db.Integer, primary_key=True)
    empresa_id         = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    cliente_id         = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    comanda_gerador_id = db.Column(db.Integer, db.ForeignKey('comandas.id'), nullable=False)
    percentual         = db.Column(db.Numeric(5, 2), nullable=False)
    valor_gerado       = db.Column(db.Numeric(10, 2), nullable=False)
    criado_em          = db.Column(db.Date, nullable=False)
    data_expiracao     = db.Column(db.Date, nullable=False)
    usado              = db.Column(db.Boolean, default=False)
    comanda_uso_id     = db.Column(db.Integer, db.ForeignKey('comandas.id'), nullable=True)

    cliente         = db.relationship('Cliente', foreign_keys=[cliente_id], backref='cashbacks')
    comanda_gerador = db.relationship('Comanda', foreign_keys=[comanda_gerador_id],
                                       backref=db.backref('cashback_gerado', uselist=False))
    comanda_uso     = db.relationship('Comanda', foreign_keys=[comanda_uso_id], backref='cashbacks_usados')


class ComandaItem(db.Model):
    __tablename__ = 'comanda_itens'
    id                   = db.Column(db.Integer, primary_key=True)
    comanda_id           = db.Column(db.Integer, db.ForeignKey('comandas.id'), nullable=False)
    servico_id           = db.Column(db.Integer, db.ForeignKey('servicos.id'), nullable=True)
    produto_id           = db.Column(db.Integer, db.ForeignKey('produtos.id'), nullable=True)
    profissional_id      = db.Column(db.Integer, db.ForeignKey('profissionais.id'), nullable=True)
    descricao            = db.Column(db.String(150), nullable=False)
    valor                = db.Column(db.Numeric(10, 2), nullable=False)
    quantidade           = db.Column(db.Integer, default=1)
    comissao_valor       = db.Column(db.Numeric(10, 2), nullable=True)
    comissao_tipo        = db.Column(db.String(1), default='%')
    comissao_paga        = db.Column(db.Boolean, default=False)
    comissao_data_pag    = db.Column(db.Date)
    comissao_forma_pag   = db.Column(db.String(30))
    venda_pacote_item_id = db.Column(db.Integer, db.ForeignKey('venda_pacote_itens.id'), nullable=True)
    servico              = db.relationship('Servico', backref='comanda_itens')
    produto              = db.relationship('Produto', backref='comanda_itens')
    profissional         = db.relationship('Profissional', backref='comanda_itens')

    @property
    def taxa_descontada(self):
        """Parcela da taxa das formas de pagamento (com 'Descontar Taxas' ativo) atribuída
        a este item, rateada proporcionalmente ao valor do item dentro da comanda."""
        from decimal import Decimal
        comanda = self.comanda
        if not comanda or not comanda.pagamentos:
            return Decimal('0')
        subtotal = comanda.valor_total
        if not subtotal:
            return Decimal('0')

        total_taxa = Decimal('0')
        for pag in comanda.pagamentos:
            forma_cfg = FormaPagamento.query.filter_by(
                empresa_id=comanda.empresa_id,
                codigo=pag.forma_pagamento,
                descontar_taxas=True,
            ).first()
            if not forma_cfg:
                continue
            pct = (forma_cfg.taxa_administracao or 0) + (forma_cfg.impostos or 0) + (forma_cfg.juros_antecipacao or 0)
            total_taxa += (pag.valor or 0) * pct / 100 + (forma_cfg.taxa_fixa or 0)

        if total_taxa <= 0:
            return Decimal('0')
        item_valor = (self.valor or 0) * (self.quantidade or 1)
        return total_taxa * item_valor / subtotal

    @property
    def comissao_calculada(self):
        from decimal import Decimal
        if not self.comissao_valor:
            return Decimal('0')
        if self.comissao_tipo == 'R':
            return self.comissao_valor
        base = (self.valor or 0) * (self.quantidade or 1) - self.taxa_descontada
        if base < 0:
            base = Decimal('0')
        return base * self.comissao_valor / 100


class PagamentoComanda(db.Model):
    __tablename__ = 'pagamentos_comanda'
    id              = db.Column(db.Integer, primary_key=True)
    comanda_id      = db.Column(db.Integer, db.ForeignKey('comandas.id'), nullable=False)
    forma_pagamento = db.Column(db.String(20), nullable=False)
    valor           = db.Column(db.Numeric(10, 2), nullable=False)
    parcelas        = db.Column(db.Integer, default=1)
    data_pagamento  = db.Column(db.Date)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)


class RecebimentoCliente(db.Model):
    """Quitação de saldo devedor registrada diretamente no cadastro do cliente."""
    __tablename__ = 'recebimentos_clientes'
    id              = db.Column(db.Integer, primary_key=True)
    cliente_id      = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    valor           = db.Column(db.Numeric(10, 2), nullable=False)
    forma_pagamento = db.Column(db.String(30), nullable=False)
    data            = db.Column(db.Date, nullable=False)
    observacao      = db.Column(db.String(250))
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id      = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    cliente         = db.relationship('Cliente', backref='recebimentos')


class ContaPagar(db.Model):
    __tablename__ = 'contas_pagar'
    id              = db.Column(db.Integer, primary_key=True)
    descricao       = db.Column(db.String(200), nullable=False)
    valor           = db.Column(db.Numeric(10, 2), nullable=False)
    vencimento      = db.Column(db.Date, nullable=False)
    categoria       = db.Column(db.String(100))  # legado (texto livre) — mantido só pra não perder dados antigos; novas contas usam categoria_id
    categoria_id    = db.Column(db.Integer, db.ForeignKey('categorias_financeiras.id'), nullable=True)
    unidade_id      = db.Column(db.Integer, db.ForeignKey('unidades.id'), nullable=True)
    fornecedor      = db.Column(db.String(100))
    status          = db.Column(db.String(20), default='pendente')  # pendente, pago, cancelado
    forma_pagamento = db.Column(db.String(30))
    data_pagamento  = db.Column(db.Date)
    observacoes     = db.Column(db.Text)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id      = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    categoria_financeira = db.relationship('CategoriaFinanceira', foreign_keys=[categoria_id],
                                            backref='contas_pagar')
    unidade              = db.relationship('Unidade', backref='contas_pagar')


class ContaReceber(db.Model):
    __tablename__ = 'contas_receber'
    id               = db.Column(db.Integer, primary_key=True)
    descricao        = db.Column(db.String(200), nullable=False)
    valor            = db.Column(db.Numeric(10, 2), nullable=False)
    vencimento       = db.Column(db.Date, nullable=False)
    categoria_id     = db.Column(db.Integer, db.ForeignKey('categorias_financeiras.id'), nullable=True)
    unidade_id       = db.Column(db.Integer, db.ForeignKey('unidades.id'), nullable=True)
    cliente_id       = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)
    comanda_id       = db.Column(db.Integer, db.ForeignKey('comandas.id'), nullable=True)
    status           = db.Column(db.String(20), default='pendente')  # pendente, recebido, cancelado
    forma_pagamento  = db.Column(db.String(30))
    data_recebimento = db.Column(db.Date)
    observacoes      = db.Column(db.Text)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id       = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    cliente          = db.relationship('Cliente', backref='contas_receber')
    comanda          = db.relationship('Comanda', backref='contas_receber', foreign_keys=[comanda_id])
    categoria_financeira = db.relationship('CategoriaFinanceira', foreign_keys=[categoria_id],
                                            backref='contas_receber')
    unidade              = db.relationship('Unidade', backref='contas_receber')


class AnamneseCorporal(db.Model):
    __tablename__ = 'anamnese_corporal'
    id                            = db.Column(db.Integer, primary_key=True)
    cliente_id                    = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False, unique=True)
    motivo_visita                 = db.Column(db.String(200))
    tratamentos_anteriores        = db.Column(db.String(3))
    quais_tratamentos_anteriores  = db.Column(db.Text)
    resultados_tratamentos        = db.Column(db.Text)
    antecedentes_pessoais         = db.Column(db.Text)
    antecedentes_familiares       = db.Column(db.Text)
    antecedentes_alergicos        = db.Column(db.String(3))
    quais_antecedentes_alergicos  = db.Column(db.Text)
    antecedentes_cirurgicos       = db.Column(db.String(3))
    quais_antecedentes_cirurgicos = db.Column(db.Text)
    atividade_fisica              = db.Column(db.String(3))
    frequencia_atividade          = db.Column(db.String(100))
    horas_sono                    = db.Column(db.String(50))
    toma_alcool                   = db.Column(db.String(50))
    fuma                          = db.Column(db.String(3))
    preenchimento                 = db.Column(db.String(3))
    toma_sol                      = db.Column(db.String(50))
    roupas_apertadas              = db.Column(db.String(3))
    tipo_alimentacao              = db.Column(db.Text)
    muito_apetite                 = db.Column(db.String(3))
    intestino_preso               = db.Column(db.String(3))
    consumo_agua                  = db.Column(db.String(50))
    urina                         = db.Column(db.String(50))
    posicao_dia                   = db.Column(db.String(100))
    usa_diu                       = db.Column(db.String(3))
    gravidez                      = db.Column(db.String(3))
    menopausa                     = db.Column(db.String(3))
    num_gestacoes                 = db.Column(db.String(50))
    menstruacao_regular           = db.Column(db.String(3))
    uso_medicamentos              = db.Column(db.String(3))
    quais_remedios                = db.Column(db.String(200))
    updated_at                    = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    cliente                       = db.relationship('Cliente', backref=db.backref('anamnese_corporal', uselist=False))


class Cliente(db.Model):
    __tablename__ = 'clientes'
    id               = db.Column(db.Integer, primary_key=True)
    nome             = db.Column(db.String(100), nullable=False)
    telefone         = db.Column(db.String(20),  nullable=False)
    email            = db.Column(db.String(120))
    cpf              = db.Column(db.String(14))
    aniversario      = db.Column(db.Date)
    sexo             = db.Column(db.String(10))
    bloqueado        = db.Column(db.Boolean, default=False)
    saldo            = db.Column(db.Numeric(10, 2), default=0)  # >0 crédito, <0 dívida
    cep              = db.Column(db.String(9))
    endereco         = db.Column(db.String(150))
    numero           = db.Column(db.String(10))
    complemento      = db.Column(db.String(80))
    bairro           = db.Column(db.String(80))
    cidade           = db.Column(db.String(80))
    estado           = db.Column(db.String(2))
    descricao        = db.Column(db.Text)
    telefone_fixo    = db.Column(db.String(20))
    telefone_celular = db.Column(db.String(20))
    como_conheceu    = db.Column(db.String(150))
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at       = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    empresa_id       = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)

    def _cashbacks_validos(self):
        from datetime import date
        hoje = date.today()
        return [cb for cb in self.cashbacks if not cb.usado and cb.data_expiracao >= hoje]

    @property
    def cashback_percentual_disponivel(self):
        from decimal import Decimal
        return sum((cb.percentual for cb in self._cashbacks_validos()), Decimal('0'))

    @property
    def cashback_valor_disponivel(self):
        """Informativo: soma do valor (R$) que cada cashback válido gerou
        na época — não é "quanto ela resgata agora" (isso depende do valor
        líquido da comanda em que for aplicado, ver cashback_percentual_disponivel)."""
        from decimal import Decimal
        return sum((cb.valor_gerado for cb in self._cashbacks_validos()), Decimal('0'))


# ── Pacotes ───────────────────────────────────────────────────────────────────

class Pacote(db.Model):
    __tablename__ = 'pacotes'
    id         = db.Column(db.Integer, primary_key=True)
    nome       = db.Column(db.String(150), nullable=False)
    descricao  = db.Column(db.String(500))
    ativo      = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    itens      = db.relationship('PacoteItem', backref='pacote', cascade='all, delete-orphan')

    @property
    def valor_total(self):
        from decimal import Decimal
        return sum((i.valor_unitario or Decimal('0')) * (i.quantidade or 1) for i in self.itens) or Decimal('0')


class PacoteItem(db.Model):
    __tablename__ = 'pacote_itens'
    id             = db.Column(db.Integer, primary_key=True)
    pacote_id      = db.Column(db.Integer, db.ForeignKey('pacotes.id'), nullable=False)
    servico_id     = db.Column(db.Integer, db.ForeignKey('servicos.id'), nullable=False)
    quantidade     = db.Column(db.Integer, default=1, nullable=False)
    valor_unitario = db.Column(db.Numeric(10, 2), nullable=False)
    servico        = db.relationship('Servico', backref='pacote_itens')


class VendaPacote(db.Model):
    __tablename__ = 'vendas_pacote'
    id           = db.Column(db.Integer, primary_key=True)
    pacote_id    = db.Column(db.Integer, db.ForeignKey('pacotes.id'), nullable=True)
    cliente_id   = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)
    nome_cliente = db.Column(db.String(100))
    comanda_id   = db.Column(db.Integer, db.ForeignKey('comandas.id'), nullable=True)
    data_venda   = db.Column(db.Date, nullable=False)
    nome_pacote  = db.Column(db.String(150))
    valor_total  = db.Column(db.Numeric(10, 2), nullable=False)
    status       = db.Column(db.String(20), default='ativo')  # ativo, concluido, cancelado
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    empresa_id   = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=True)
    pacote       = db.relationship('Pacote', backref='vendas')
    cliente      = db.relationship('Cliente', backref='vendas_pacote')
    comanda      = db.relationship('Comanda', backref=db.backref('venda_pacote', uselist=False),
                                   foreign_keys=[comanda_id])
    itens        = db.relationship('VendaPacoteItem', backref='venda', cascade='all, delete-orphan')

    @property
    def sessoes_total(self):
        return sum(i.quantidade_total for i in self.itens)

    @property
    def sessoes_usadas(self):
        return sum(i.quantidade_usada for i in self.itens)

    @property
    def sessoes_restantes(self):
        return self.sessoes_total - self.sessoes_usadas


class VendaPacoteItem(db.Model):
    __tablename__ = 'venda_pacote_itens'
    id               = db.Column(db.Integer, primary_key=True)
    venda_pacote_id  = db.Column(db.Integer, db.ForeignKey('vendas_pacote.id'), nullable=False)
    pacote_item_id   = db.Column(db.Integer, db.ForeignKey('pacote_itens.id'), nullable=True)
    servico_id       = db.Column(db.Integer, db.ForeignKey('servicos.id'), nullable=True)
    descricao        = db.Column(db.String(150), nullable=False)
    quantidade_total = db.Column(db.Integer, default=1, nullable=False)
    quantidade_usada = db.Column(db.Integer, default=0, nullable=False)
    servico          = db.relationship('Servico', backref='venda_pacote_itens')
    pacote_item      = db.relationship('PacoteItem', backref='venda_itens')
    comanda_usos     = db.relationship('ComandaItem', backref='venda_pacote_item',
                                       foreign_keys='ComandaItem.venda_pacote_item_id')

    @property
    def quantidade_restante(self):
        return self.quantidade_total - self.quantidade_usada


# ── Atendimento por IA (WhatsApp, plano PRO) ────────────────────────────────

INTENTS_MENU_IA = [
    ('BOOKING',                'Agendar horário'),
    ('APPOINTMENT_MANAGEMENT', 'Meu agendamento'),
    ('SERVICES',               'Serviços e valores'),
    ('INFORMATION',            'Informações'),
    ('HUMAN_HANDOFF',          'Falar com atendente'),
]

EVENTOS_IA_TIPOS = [
    'AI_MENU_DISPLAYED', 'AI_MENU_OPTION_SELECTED',
    'AI_BOOKING_STARTED', 'AI_BOOKING_COMPLETED',
    'AI_APPOINTMENT_VIEWED', 'AI_APPOINTMENT_RESCHEDULED', 'AI_APPOINTMENT_CANCELLED',
    'AI_SERVICES_VIEWED', 'AI_INFORMATION_VIEWED',
    'AI_HUMAN_HANDOFF', 'AI_ERROR', 'AI_FALLBACK_REGRA',
    'RR_HANDOFF',
]


class InformacaoEstabelecimento(db.Model):
    """Dados do estabelecimento exibidos pelo intent INFORMATION do atendimento por
    IA. 1:1 com Empresa. Textos livres de propósito geral — sem campos específicos
    de segmento (salão/clínica/barbearia), pra manter o motor genérico."""
    __tablename__ = 'informacoes_estabelecimento'
    id                      = db.Column(db.Integer, primary_key=True)
    empresa_id              = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False, unique=True)
    endereco                = db.Column(db.String(250))
    cidade                  = db.Column(db.String(80))
    estado                  = db.Column(db.String(2))
    cep                     = db.Column(db.String(9))
    horario_funcionamento   = db.Column(db.Text)   # texto livre, ex: "Seg-Sex 9h-19h\nSáb 9h-13h"
    formas_pagamento_texto  = db.Column(db.Text)   # texto livre, ex: "Pix, cartão de crédito/débito, dinheiro"
    observacoes             = db.Column(db.Text)   # estacionamento, política de cancelamento, wifi etc
    updated_at              = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    empresa = db.relationship('Empresa', backref=db.backref('info_estabelecimento', uselist=False))


class AtendimentoIAMenuConfig(db.Model):
    """Configuração do menu de atendimento por IA de uma empresa (1:1)."""
    __tablename__ = 'atendimento_ia_menu_config'
    id         = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False, unique=True)
    titulo     = db.Column(db.String(200), default='Olá! 👋 Como posso ajudar?')
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    empresa = db.relationship('Empresa', backref=db.backref('ia_menu_config', uselist=False))
    opcoes  = db.relationship('AtendimentoIAMenuOpcao', backref='menu_config',
                               cascade='all, delete-orphan', order_by='AtendimentoIAMenuOpcao.ordem')


class AtendimentoIAMenuOpcao(db.Model):
    """Uma opção do menu de atendimento por IA. `intent` é a CHAVE INTERNA fixa
    (um dos valores de INTENTS_MENU_IA) — nunca editável pelo tenant. `label`,
    `ordem` e `ativo` são o que o painel admin edita."""
    __tablename__ = 'atendimento_ia_menu_opcoes'
    id             = db.Column(db.Integer, primary_key=True)
    menu_config_id = db.Column(db.Integer, db.ForeignKey('atendimento_ia_menu_config.id'), nullable=False)
    intent         = db.Column(db.String(30), nullable=False)
    label          = db.Column(db.String(100), nullable=False)
    ordem          = db.Column(db.Integer, default=0)
    ativo          = db.Column(db.Boolean, default=True)

    __table_args__ = (db.UniqueConstraint('menu_config_id', 'intent', name='uq_menu_opcao_intent'),)


class AtendimentoIAConversa(db.Model):
    """Estado da conversa ativa de atendimento por IA entre um telefone e um
    tenant. 1 linha por (empresa_id, telefone) — WhatsApp é inerentemente 1:1
    telefone<->conversa."""
    __tablename__ = 'atendimento_ia_conversas'
    id             = db.Column(db.Integer, primary_key=True)
    empresa_id     = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    lead_id        = db.Column(db.Integer, db.ForeignKey('leads.id'), nullable=True)
    telefone       = db.Column(db.String(20), nullable=False)
    intent_ativo   = db.Column(db.String(30), nullable=True)   # None = está no menu principal
    estado         = db.Column(db.String(30), nullable=True)   # sub-etapa livre, ex: 'aguardando_data'
    contexto_json  = db.Column(db.Text)   # json.dumps({...slots coletados...})
    criado_em      = db.Column(db.DateTime, default=datetime.utcnow)
    atualizado_em  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint('empresa_id', 'telefone', name='uq_ia_conversa_empresa_telefone'),)

    lead = db.relationship('Lead')

    def get_contexto(self) -> dict:
        import json
        return json.loads(self.contexto_json) if self.contexto_json else {}

    def set_contexto(self, d: dict) -> None:
        import json
        self.contexto_json = json.dumps(d, ensure_ascii=False)


class AtendimentoIAEvento(db.Model):
    """Log de auditoria dos eventos do atendimento por IA — um evento de negócio
    por linha (AI_MENU_DISPLAYED, AI_BOOKING_COMPLETED etc), sempre associado ao
    tenant. Sem FKs obrigatórios além de empresa_id (cliente pode não estar
    cadastrado, agendamento só existe em alguns eventos)."""
    __tablename__ = 'atendimento_ia_eventos'
    id             = db.Column(db.Integer, primary_key=True)
    empresa_id     = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    lead_id        = db.Column(db.Integer, db.ForeignKey('leads.id'), nullable=True)
    cliente_id     = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)
    agendamento_id = db.Column(db.Integer, db.ForeignKey('agendamentos.id'), nullable=True)
    conversa_id    = db.Column(db.Integer, db.ForeignKey('atendimento_ia_conversas.id'), nullable=True)
    tipo           = db.Column(db.String(40), nullable=False)
    intent         = db.Column(db.String(30), nullable=True)
    detalhes       = db.Column(db.Text)
    criado_em      = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.Index('ix_ia_evento_empresa_criado', 'empresa_id', 'criado_em'),
        db.Index('ix_ia_evento_empresa_tipo', 'empresa_id', 'tipo'),
    )


STATUS_COMERCIAL_RR = [
    ('novo_lead',                     'Novo lead'),
    ('em_atendimento_ia',             'Em atendimento pela IA'),
    ('em_qualificacao',               'Em qualificação'),
    ('aguardando_cliente',            'Aguardando cliente'),
    ('aguardando_atendimento_humano', 'Aguardando atendimento humano'),
    ('em_atendimento_humano',         'Em atendimento humano'),
    ('agendamento_confirmado',        'Agendamento confirmado pela equipe'),
    ('servico_realizado',             'Serviço realizado'),
    ('perdido',                       'Perdido'),
    ('sem_interesse',                 'Sem interesse'),
]
# Substitui a lista anterior (Fase 3) pelos 10 nomes da especificação
# funcional (Fase 5) — classificação quente/morno/frio (`classificacao`)
# já era e continua sendo um campo independente deste.

INTENTS_MENU_RR = [
    ('ILUMINAR',   '✨ Quero iluminar meu visual'),
    ('COR',        '🎨 Quero renovar minha cor'),
    ('TRATAMENTO', '💆‍♀️ Quero recuperar meus cabelos'),
    ('CORTE',      '✂️ Quero mudar meu corte'),
    ('SALAO',      '💖 Quero conhecer o salão'),
    ('HUMANO',     '💬 Quero falar com uma especialista'),
]


class RenataRosaMenuConfig(db.Model):
    """Menu principal configurável do funil da Renata Rosa (Fase 5) — mesmo
    padrão de AtendimentoIAMenuConfig (ai_attendance/menu.py), tabela própria
    pra manter o isolamento do motor genérico. 1:1 com Empresa."""
    __tablename__ = 'renata_rosa_menu_config'
    id         = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False, unique=True)
    titulo     = db.Column(db.Text)  # mensagem de boas-vindas completa (não só um título curto)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    opcoes = db.relationship('RenataRosaMenuOpcao', backref='menu_config',
                              cascade='all, delete-orphan', order_by='RenataRosaMenuOpcao.ordem')


class RenataRosaMenuOpcao(db.Model):
    """Uma opção do menu principal do funil da Renata Rosa. `intent` é a
    chave interna fixa (um dos valores de INTENTS_MENU_RR) — nunca editável
    pelo tenant; `label`/`ordem`/`ativo` são o que o painel admin edita."""
    __tablename__ = 'renata_rosa_menu_opcoes'
    id             = db.Column(db.Integer, primary_key=True)
    menu_config_id = db.Column(db.Integer, db.ForeignKey('renata_rosa_menu_config.id'), nullable=False)
    intent         = db.Column(db.String(20), nullable=False)
    label          = db.Column(db.String(150), nullable=False)
    ordem          = db.Column(db.Integer, default=0)
    ativo          = db.Column(db.Boolean, default=True)

    __table_args__ = (db.UniqueConstraint('menu_config_id', 'intent', name='uq_rr_menu_opcao_intent'),)


class RenataRosaFunilLead(db.Model):
    """Estado do funil de qualificação de leads bespoke da Renata Rosa Beauty
    Concept (ver pacote renata_rosa_bot/) — 1:1 com Lead. Isolado do motor
    genérico ai_attendance: não reaproveita AtendimentoIAConversa porque esse
    funil precisa persistir indefinidamente (sem staleness que reinicie o
    fluxo) e guardar respostas tipadas pra recalcular a pontuação a qualquer
    momento. Nunca usado por nenhum outro tenant (gate em renata_rosa_bot/gating.py)."""
    __tablename__ = 'renata_rosa_funil_leads'
    id                     = db.Column(db.Integer, primary_key=True)
    lead_id                = db.Column(db.Integer, db.ForeignKey('leads.id'), nullable=False)
    empresa_id             = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)

    estado                 = db.Column(db.String(30), default='menu_principal')
    estado_anterior        = db.Column(db.String(30), nullable=True)
    fluxo                  = db.Column(db.String(20), nullable=True)
    # 'mechas_coloracao' | 'corte_tratamento' | 'cliente_existente'

    servico_opcao_idx      = db.Column(db.Integer, nullable=True)   # RN02: 1-5
    servico_opcao_label    = db.Column(db.String(100), nullable=True)
    servico_identificado   = db.Column(db.Boolean, nullable=True)   # clareza do serviço (RN09)
    prazo_opcao            = db.Column(db.Integer, nullable=True)   # RN03: 1-4
    historico_cabelo_opcao = db.Column(db.Integer, nullable=True)   # RN04: 1-5 (sem pontuação)
    investimento_opcao     = db.Column(db.Integer, nullable=True)   # RN05: 1-3
    avaliacao_opcao        = db.Column(db.Integer, nullable=True)   # RN06: 1-3
    agendamento_opcao      = db.Column(db.Integer, nullable=True)   # RN08: 1-3

    contador_nao_entendido = db.Column(db.Integer, default=0)       # RN14: 2x seguidas -> handoff

    # Fase 5 — motor com NLU real. `topico_ativo` substitui `fluxo`/`estado`
    # acima (mantidos sem uso novo, só por compatibilidade aditiva de banco)
    # como a fonte de verdade de em qual dos 6 tópicos do menu (INTENTS_MENU_RR)
    # a conversa está, ou None = ainda no menu principal.
    topico_ativo           = db.Column(db.String(20), nullable=True)
    forcar_quente          = db.Column(db.Boolean, default=False)  # RN seção 5.3: pedido explícito de agendar => Quente, não importa o score

    # Fase 5b — posição na sequência de perguntas do fluxo de qualificação do
    # tópico de serviço ativo (ver renata_rosa_bot/fluxos.py). None = fora de
    # um fluxo de serviço (menu principal, SALAO, ou ainda não entrou em um).
    pergunta_idx           = db.Column(db.Integer, nullable=True)

    # Flags de pontuação (seção 5.1) — cada critério conta 1x por ciclo de
    # qualificação; zeradas no reset (ver estado.py::resetar_estado).
    pt_servico_especifico        = db.Column(db.Boolean, default=False)  # +15
    pt_resultado_desejado        = db.Column(db.Boolean, default=False)  # +10
    pt_referencia_foto           = db.Column(db.Boolean, default=False)  # +10
    pt_prazo_informado           = db.Column(db.Boolean, default=False)  # +15
    pt_prazo_15dias              = db.Column(db.Boolean, default=False)  # +20
    pt_perguntou_valores         = db.Column(db.Boolean, default=False)  # +10
    pt_perguntou_disponibilidade = db.Column(db.Boolean, default=False)  # +20
    pt_pediu_humano_contratar    = db.Column(db.Boolean, default=False)  # +25
    pt_intencao_agendar          = db.Column(db.Boolean, default=False)  # +30

    # Texto livre extraído pela NLU (não pontuação em si, usado no resumo
    # pra recepcionista, seção 8).
    resultado_desejado_texto = db.Column(db.Text, nullable=True)
    prazo_texto              = db.Column(db.Text, nullable=True)

    score_total            = db.Column(db.Integer, nullable=True)   # RN09, sempre recalculado do zero
    classificacao          = db.Column(db.String(10), nullable=True)  # 'quente'|'morno'|'frio'

    # Status comercial (ver STATUS_COMERCIAL_RR), independente de
    # `classificacao` acima. Só muda através de
    # renata_rosa_bot/status_comercial.py::definir_status(), que também
    # grava o histórico em RenataRosaFunilStatusHistorico.
    status_comercial       = db.Column(db.String(30), default='novo_lead')
    motivo_nao_convertido  = db.Column(db.Text, nullable=True)  # RN18 #12 — opcional, anotado pela atendente

    # RN18 #8/9/10 — vínculo manual (a atendente escolhe) com o Agendamento
    # real que nasceu desse lead; a Comanda (quando existir) vem de graça
    # via Comanda.agendamento_id, não precisa de um 2º campo de vínculo.
    agendamento_vinculado_id = db.Column(db.Integer, db.ForeignKey('agendamentos.id'), nullable=True)

    transcricao            = db.Column(db.Text, nullable=True)      # histórico bot/cliente pro resumo (RN14)
    resumo_enviado         = db.Column(db.Boolean, default=False)   # evita nota duplicada em retry

    criado_em              = db.Column(db.DateTime, default=datetime.utcnow)
    atualizado_em          = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint('lead_id', name='uq_rr_funil_lead'),)

    lead = db.relationship('Lead', backref=db.backref('funil_rr', uselist=False))
    agendamento_vinculado = db.relationship('Agendamento')


class RenataRosaFunilFoto(db.Model):
    """Fotos recebidas via WhatsApp no funil da Renata Rosa (RN07) — N por
    Lead, diferente de RenataRosaFunilLead (que é 1:1). `papel` é atribuído
    por ordem de chegada no ciclo atual ('atual' na 1ª, 'referencia' na 2ª,
    None nas extras); teto de quantidade em renata_rosa_bot/fotos.py."""
    __tablename__ = 'renata_rosa_funil_fotos'
    id                = db.Column(db.Integer, primary_key=True)
    lead_id           = db.Column(db.Integer, db.ForeignKey('leads.id'), nullable=False)
    empresa_id        = db.Column(db.Integer, db.ForeignKey('empresas.id'), nullable=False)
    papel             = db.Column(db.String(20), nullable=True)  # 'atual' | 'referencia' | None
    dados             = db.Column(db.LargeBinary, nullable=False)
    mime              = db.Column(db.String(50))
    media_id_whatsapp = db.Column(db.String(100))
    criado_em         = db.Column(db.DateTime, default=datetime.utcnow)

    lead = db.relationship('Lead', backref='funil_rr_fotos')


class RenataRosaFunilStatusHistorico(db.Model):
    """RN15 — uma linha por mudança real de status_comercial de um
    RenataRosaFunilLead. Só gravada por renata_rosa_bot/status_comercial.py
    ::definir_status() — nunca direto, e nunca duplicada quando o status
    não muda de verdade."""
    __tablename__ = 'renata_rosa_funil_status_historico'
    id              = db.Column(db.Integer, primary_key=True)
    funil_lead_id   = db.Column(db.Integer, db.ForeignKey('renata_rosa_funil_leads.id'), nullable=False)
    status_anterior = db.Column(db.String(30), nullable=True)
    status_novo     = db.Column(db.String(30), nullable=False)
    criado_em       = db.Column(db.DateTime, default=datetime.utcnow)

    funil_lead = db.relationship('RenataRosaFunilLead', backref='status_historico')
