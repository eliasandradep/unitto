"""Profissional.telefone é VARCHAR(20) no banco — o formulário não tinha
limite nenhum, então um telefone maior que isso estourava direto num erro
de SQL cru (psycopg2 StringDataRightTruncation) em vez de uma mensagem
amigável. _save_profissional (admin/routes.py) passa a validar o tamanho
antes de tentar salvar."""
from models import db, User, Profissional
from tests.conftest import make_empresa


def _login_admin(client, empresa):
    user = User(name='Admin', username=f'admin{empresa.id}', email=f'admin{empresa.id}@teste.com',
                empresa_id=empresa.id, role='empresa_admin')
    user.set_password('senha123')
    db.session.add(user)
    db.session.commit()
    client.post('/admin/login', data={'email': user.email, 'password': 'senha123'}, follow_redirects=True)
    return user


def test_telefone_muito_longo_nao_quebra_e_nao_salva(client):
    empresa = make_empresa()
    _login_admin(client, empresa)
    telefone_longo = '1' * 23  # > 20 chars, que é o limite da coluna

    resp = client.post('/admin/profissionais/novo', data={
        'nome': 'Gabriel Cruz', 'telefone': telefone_longo, 'perfil_acesso': 'marketing',
        'senha': 'senha123', 'confirmar_senha': 'senha123',
    }, follow_redirects=True)

    assert resp.status_code == 200
    assert 'Telefone muito longo' in resp.data.decode('utf-8')
    assert Profissional.query.filter_by(empresa_id=empresa.id, nome='Gabriel Cruz').first() is None


def test_telefone_dentro_do_limite_salva_normalmente(client):
    empresa = make_empresa()
    _login_admin(client, empresa)

    resp = client.post('/admin/profissionais/novo', data={
        'nome': 'Gabriel Cruz', 'telefone': '(11) 91111-1111', 'perfil_acesso': 'marketing',
        'senha': 'senha123', 'confirmar_senha': 'senha123',
    }, follow_redirects=True)

    assert resp.status_code == 200
    prof = Profissional.query.filter_by(empresa_id=empresa.id, nome='Gabriel Cruz').first()
    assert prof is not None
    assert prof.telefone == '(11) 91111-1111'
    assert prof.perfil_acesso == 'marketing'
