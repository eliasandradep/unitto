"""Perfil 'marketing' (Profissional.perfil_acesso='marketing') — só enxerga
telas relacionadas a marketing: Dashboard (painel de Leads), Leads,
Clientes (Listagem + Aniversários) e Relatórios > Campanhas. Sem acesso ao
resumo financeiro (gráfico de faturamento do Dashboard, tela Financeiro),
Catálogo, Configurar ou Usuários."""
from models import db, User, Profissional
from tests.conftest import make_empresa


def _login_marketing(client, empresa):
    prof = Profissional(nome='Marketing Teste', empresa_id=empresa.id, ativo=True,
                         tem_agenda=False, perfil_acesso='marketing')
    db.session.add(prof)
    db.session.flush()
    user = User(name='Marketing', username=f'marketing{empresa.id}', email=f'marketing{empresa.id}@teste.com',
                empresa_id=empresa.id, role='profissional', profissional_id=prof.id)
    user.set_password('senha123')
    db.session.add(user)
    db.session.commit()
    resp = client.post('/admin/login', data={'email': user.email, 'password': 'senha123'},
                        follow_redirects=True)
    assert resp.status_code == 200
    return user, prof


def _login_atendente(client, empresa):
    prof = Profissional(nome='Atendente Teste', empresa_id=empresa.id, ativo=True,
                         perfil_acesso='atendente')
    db.session.add(prof)
    db.session.flush()
    user = User(name='Atendente', username=f'atendente{empresa.id}', email=f'atendente{empresa.id}@teste.com',
                empresa_id=empresa.id, role='profissional', profissional_id=prof.id)
    user.set_password('senha123')
    db.session.add(user)
    db.session.commit()
    client.post('/admin/login', data={'email': user.email, 'password': 'senha123'}, follow_redirects=True)
    return user, prof


def test_marketing_acessa_leads_clientes_aniversariantes_e_campanhas(client):
    empresa = make_empresa()
    _login_marketing(client, empresa)

    for url in ('/admin/dashboard', '/admin/leads', '/admin/clientes', '/admin/clientes/aniversariantes',
                '/admin/campanhas'):
        resp = client.get(url)
        assert resp.status_code == 200, f'{url} deveria ser 200 pro marketing, veio {resp.status_code}'


def test_marketing_nao_acessa_resumo_financeiro(client):
    """Dashboard (painel de Leads) é liberado, mas o gráfico de faturamento
    embutido nele continua escondido (perm.financeiro == 'none'), e as
    rotas financeiras em si continuam bloqueadas."""
    empresa = make_empresa()
    _login_marketing(client, empresa)

    resp = client.get('/admin/dashboard')
    assert resp.status_code == 200
    assert 'chartFaturamentoDash' not in resp.data.decode('utf-8')

    for url in ('/admin/dashboard/faturamento', '/admin/financeiro', '/admin/financeiro/comandas'):
        resp = client.get(url)
        assert resp.status_code == 403, f'{url} deveria ser 403 pro marketing, veio {resp.status_code}'


def test_marketing_nao_acessa_catalogo(client):
    empresa = make_empresa()
    _login_marketing(client, empresa)

    for url in ('/admin/servicos', '/admin/profissionais', '/admin/produtos'):
        resp = client.get(url)
        assert resp.status_code == 403, f'{url} deveria ser 403 pro marketing, veio {resp.status_code}'


def test_marketing_ve_no_menu_dashboard_leads_clientes_e_campanhas(client):
    empresa = make_empresa()
    _login_marketing(client, empresa)

    html = client.get('/admin/leads').data.decode('utf-8')
    assert 'href="/admin/dashboard"' in html
    assert 'href="/admin/leads"' in html
    assert 'href="/admin/clientes"' in html
    assert 'href="/admin/clientes/aniversariantes"' in html
    assert 'href="/admin/campanhas"' in html
    assert 'href="/admin/configuracoes"' not in html
    assert 'href="/admin/users"' not in html


def test_marketing_nao_acessa_usuarios_nem_configuracoes(client):
    empresa = make_empresa()
    _login_marketing(client, empresa)

    for url in ('/admin/users', '/admin/configuracoes'):
        resp = client.get(url)
        assert resp.status_code == 403, f'{url} deveria ser 403 pro marketing, veio {resp.status_code}'


def test_atendente_continua_sem_acesso_a_campanhas(client):
    """Campanhas (Meta Ads) é restrito a administrador e marketing — demais
    perfis que já tinham acesso ao Dashboard/Leads (ex: atendente) continuam
    de fora."""
    empresa = make_empresa()
    _login_atendente(client, empresa)

    resp = client.get('/admin/campanhas')
    assert resp.status_code == 403


def test_administrador_continua_acessando_campanhas(client):
    """Regressão: Campanhas saiu de _ADMIN_ONLY_ENDPOINTS pra seu próprio
    grupo (_CAMPANHAS_ENDPOINTS/tem_acesso_campanhas) — administrador não
    pode ter perdido o acesso que já tinha, nem o link no menu."""
    empresa = make_empresa()
    user = User(name='Admin', username=f'admin{empresa.id}', email=f'admin{empresa.id}@teste.com',
                empresa_id=empresa.id, role='empresa_admin')
    user.set_password('senha123')
    db.session.add(user)
    db.session.commit()
    client.post('/admin/login', data={'email': user.email, 'password': 'senha123'}, follow_redirects=True)

    resp = client.get('/admin/campanhas')
    assert resp.status_code == 200
    assert 'href="/admin/campanhas"' in resp.data.decode('utf-8')
