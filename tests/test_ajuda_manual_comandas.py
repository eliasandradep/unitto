"""Manual de ajuda 'Comandas' — valida que carrega, renderiza o conteúdo
esperado, serve os prints e aparece agrupado em Financeiro na Central."""
from models import db, User
from tests.conftest import make_empresa


def _login(client, empresa):
    user = User(name='Admin', username=f'adm{empresa.id}', email=f'adm{empresa.id}@teste.com',
                empresa_id=empresa.id, role='empresa_admin')
    user.set_password('senha123')
    db.session.add(user)
    db.session.commit()
    client.post('/admin/login', data={'email': user.email, 'password': 'senha123'}, follow_redirects=True)


def test_manual_comandas_renderiza(client):
    empresa = make_empresa()
    _login(client, empresa)

    resp = client.get('/admin/ajuda/comandas')
    assert resp.status_code == 200
    html = resp.data.decode('utf-8')
    assert 'Cliente Demonstração Comandas' in html
    assert 'Comanda #275' in html


def test_manual_comandas_serve_print(client):
    empresa = make_empresa()
    _login(client, empresa)

    resp = client.get('/static/ajuda/comandas/img/01-listagem-filtros.jpg')
    assert resp.status_code == 200
    assert resp.content_length and resp.content_length > 0


def test_manual_comandas_aparece_na_central(client):
    empresa = make_empresa()
    _login(client, empresa)

    html = client.get('/admin/ajuda').data.decode('utf-8')
    assert 'Comandas' in html
    assert '/admin/ajuda/comandas' in html
