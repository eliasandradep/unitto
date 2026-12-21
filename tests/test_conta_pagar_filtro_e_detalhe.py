"""Contas a Pagar: o filtro aplicado na listagem (status/data/unidade/
paginação) estava sendo perdido toda vez que o usuário editava, dava baixa
ou excluía uma conta, porque as 3 ações redirecionavam direto pra
/admin/financeiro/contas-a-pagar sem repassar a query string. Agora os
formulários de ação levam os filtros atuais como campos ocultos e a rota
devolve pra mesma URL filtrada (ver _contas_pagar_redirect em
admin/routes.py). Também cobre a nova tela de visualização
(conta_pagar_detalhe), acessível pelo clique na descrição ou pelo ícone de
olho na listagem."""
from datetime import date
from decimal import Decimal

from models import db, User, ContaPagar
from tests.conftest import make_empresa


def _login(client, empresa, role='empresa_admin'):
    user = User(name='Usuário', username=f'u{empresa.id}{role}', email=f'u{empresa.id}{role}@teste.com',
                empresa_id=empresa.id, role=role)
    user.set_password('senha123')
    db.session.add(user)
    db.session.commit()
    client.post('/admin/login', data={'email': user.email, 'password': 'senha123'}, follow_redirects=True)
    return user


def _criar_conta(empresa, **kwargs):
    kwargs.setdefault('descricao', 'Aluguel')
    kwargs.setdefault('valor', Decimal('100.00'))
    kwargs.setdefault('vencimento', date.today())
    cp = ContaPagar(empresa_id=empresa.id, **kwargs)
    db.session.add(cp)
    db.session.commit()
    return cp


def test_filtro_preservado_apos_editar(client):
    empresa = make_empresa()
    cp = _criar_conta(empresa)
    _login(client, empresa)

    resp = client.post(f'/admin/financeiro/contas-a-pagar/{cp.id}/editar', data={
        'descricao': 'Aluguel (atualizado)', 'valor': '150,00', 'vencimento': date.today().isoformat(),
        'status': 'pago', 'dt_ini': '2026-01-01', 'dt_fim': '2026-12-31', 'per_page': '100',
    }, follow_redirects=False)
    assert resp.status_code == 302
    assert 'status=pago' in resp.location
    assert 'dt_ini=2026-01-01' in resp.location
    assert 'dt_fim=2026-12-31' in resp.location
    assert 'per_page=100' in resp.location


def test_filtro_preservado_apos_baixa(client):
    empresa = make_empresa()
    cp = _criar_conta(empresa)
    _login(client, empresa)

    resp = client.post(f'/admin/financeiro/contas-a-pagar/{cp.id}/pagar', data={
        'forma_pagamento': 'pix', 'status': 'pendente', 'dt_fim': '2026-12-31',
    }, follow_redirects=False)
    assert resp.status_code == 302
    assert 'status=pendente' in resp.location
    assert 'dt_fim=2026-12-31' in resp.location


def test_filtro_preservado_apos_excluir(client):
    empresa = make_empresa()
    cp = _criar_conta(empresa)
    _login(client, empresa)

    resp = client.post(f'/admin/financeiro/contas-a-pagar/{cp.id}/excluir', data={
        'status': 'pendente', 'per_page': '25',
    }, follow_redirects=False)
    assert resp.status_code == 302
    assert 'status=pendente' in resp.location
    assert 'per_page=25' in resp.location


def test_redirect_sem_filtro_quando_nenhum_enviado(client):
    empresa = make_empresa()
    cp = _criar_conta(empresa)
    _login(client, empresa)

    resp = client.post(f'/admin/financeiro/contas-a-pagar/{cp.id}/excluir', data={}, follow_redirects=False)
    assert resp.status_code == 302
    assert resp.location.rstrip('/').endswith('/admin/financeiro/contas-a-pagar')


def test_visualiza_detalhe_da_conta(client):
    empresa = make_empresa()
    cp = _criar_conta(empresa, fornecedor='Fornecedor Teste', observacoes='obs teste')
    _login(client, empresa)

    resp = client.get(f'/admin/financeiro/contas-a-pagar/{cp.id}')
    assert resp.status_code == 200
    html = resp.data.decode('utf-8')
    assert 'Aluguel' in html
    assert 'Fornecedor Teste' in html
    assert 'obs teste' in html


def test_detalhe_isolado_por_tenant():
    empresa_a = make_empresa()
    empresa_b = make_empresa()
    cp_b = _criar_conta(empresa_b)
    from app import app as flask_app
    client_a = flask_app.test_client()
    _login(client_a, empresa_a)
    resp = client_a.get(f'/admin/financeiro/contas-a-pagar/{cp_b.id}')
    assert resp.status_code == 404


def test_listagem_tem_link_de_descricao_e_icone_de_olho(client):
    empresa = make_empresa()
    cp = _criar_conta(empresa)
    _login(client, empresa)

    html = client.get('/admin/financeiro/contas-a-pagar').data.decode('utf-8')
    assert f'/admin/financeiro/contas-a-pagar/{cp.id}"' in html
    assert 'Ver detalhes' in html
