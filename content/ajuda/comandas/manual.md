---
slug: comandas
titulo: Comandas
modulo: financeiro
modulo_nome: Financeiro
ordem: 20
resumo: Registre numa comanda os serviços e produtos de cada atendimento, aplique desconto e feche a venda com a forma de pagamento usada.
palavras_chave: [comanda, venda, nova venda, atendimento, fechar comanda, faturar, pagamento, desconto, produto, serviço, conta, caixa]
publico: [admin, recepcao]
versao: 1
atualizado_em: 2026-12-21

contextos: []
---

# Comandas

A comanda é a "conta" de um atendimento: nela você lança os serviços e produtos que a cliente consumiu, aplica um desconto, se houver, e registra como ela pagou. Use uma comanda para cada atendimento ou venda no balcão. Enquanto houver saldo a receber ela fica **Aberta**. Quando o pagamento cobre todo o saldo, o sistema muda a comanda para **Fechada** sozinho.

> Os prints usam uma cliente de teste ("Cliente Demonstração Comandas"), com um serviço de R$ 150,00 (Corte com finalização), um produto de teste de R$ 50,00 ("Produto Demonstração Comandas"), desconto de R$ 20,00 e pagamento de R$ 180,00 via PIX.

<a id="listagem"></a>
## Como encontrar suas comandas

<a id="passo-1"></a>
### 1. Abra a listagem e use os filtros

No menu lateral, clique em **Financeiro > Comandas**. No topo da tela ficam os filtros: **Cliente**, **Responsável**, **Data início**, **Data fim** e **Status** (Todas, Aberta ou Fechada). Preencha o que quiser e clique em **Buscar**. Para limpar os filtros, clique em **Exibir todas**.

![Listagem de comandas com o filtro Cliente preenchido com o nome da cliente de demonstração](img/01-listagem-filtros.jpg)

*O filtro Cliente traz "Cliente Demonstração Comandas" e o período vai de 21/12/2026 a 20/01/2027. Como ela ainda não tem comanda, aparece "Nenhuma comanda encontrada para o período."*

<a id="criar"></a>
## Como criar uma nova comanda

<a id="passo-2"></a>
### 2. Clique em + Criar > Nova Venda / Comanda

No topo de qualquer tela, clique no botão azul **+ Criar** e escolha **Nova Venda / Comanda**. Na tela de comandas também dá para usar o botão **+ Nova Comanda**.

![Menu + Criar aberto com a opção Nova Venda / Comanda destacada](img/02-menu-criar-nova-venda.jpg)

*O menu + Criar mostra "Nova Venda / Comanda" logo abaixo de "Novo Bloqueio".*

<a id="passo-3"></a>
### 3. Preencha os dados da comanda

Confira a **Data** (vem preenchida com o dia de hoje) e deixe o **Status** como **Aberta**. Digite o **Nome do cliente** e selecione a cliente em **Cadastro do cliente**, para ligar a comanda ao cadastro dela. Se quiser, escolha o **Responsável** e a **Unidade**.

![Formulário Nova Comanda com a cliente de demonstração selecionada](img/03-dados-da-comanda.jpg)

*Nome do cliente e Cadastro do cliente mostram "Cliente Demonstração Comandas". Logo abaixo aparece "Sem saldo.", ou seja, a cliente não tem crédito nem dívida.*

<a id="itens"></a>
## Como lançar serviços e produtos

<a id="passo-4"></a>
### 4. Escolha o serviço

Role a tela até o quadro **Serviços / Produtos**. Na linha **Serviço**, escolha o serviço na lista. O **Valor (R$)** é preenchido com o preço cadastrado e pode ser alterado se precisar. Ajuste a **Qtd**, se for o caso.

![Linha Serviço com Corte com finalização selecionado e valor 150,00](img/04-servico-selecionado.jpg)

*O serviço "Corte com finalização — R$ 150,00" está selecionado, com Valor 150,00 e Qtd 1.*

<a id="passo-5"></a>
### 5. Clique em Inserir

Clique em **Inserir**, ao lado da linha do serviço. O serviço entra na lista da comanda, e o quadro **Resumo**, à direita, é atualizado na hora.

![Serviço inserido na comanda e Resumo com subtotal de R$ 150,00](img/05-servico-inserido.jpg)

*A lista passa a ter "Corte com finalização" por 150,00, e o Resumo mostra Subtotal R$ 150,00 e Saldo R$ 150,00.*

<a id="passo-6"></a>
### 6. Lance o produto do mesmo jeito

Na linha **Produto**, escolha o produto (a lista mostra o preço e o estoque atual), confira o valor e a quantidade e clique em **Inserir**.

![Serviço e produto lançados e Resumo com subtotal de R$ 200,00](img/06-produto-inserido.jpg)

*Agora são dois itens: "Corte com finalização" (150,00) e "Produto Demonstração Comandas" (50,00). Subtotal: R$ 200,00.*

<a id="desconto"></a>
## Como aplicar um desconto

<a id="passo-7"></a>
### 7. Informe o desconto em reais

Volte ao quadro **Dados da Comanda** e digite o valor no campo **Desconto (R$)**. O desconto é em reais, não em porcentagem. O Resumo desconta o valor do saldo na hora.

![Campo Desconto com 20,00 e Resumo com saldo de R$ 180,00](img/07-desconto-aplicado.jpg)

*Com Desconto 20,00, o Resumo mostra Subtotal R$ 200,00, Desconto R$ 20,00 e Saldo R$ 180,00.*

<a id="passo-8"></a>
### 8. Salve a comanda

Role até o fim e clique em **Salvar comanda**. A comanda recebe um número e continua **Aberta** até ser paga.

![Comanda #275 salva, com a mensagem Comanda criada](img/08-comanda-salva-aberta.jpg)

*Aparece "Comanda criada." e o título muda para "Comanda #275". O aviso amarelo diz: "Ao fechar, R$ 180,00 serão lançados como dívida de Cliente Demonstração Comandas."*

<a id="fechar"></a>
## Como fechar a comanda e registrar o pagamento

<a id="passo-9"></a>
### 9. Escolha a forma de pagamento

Na comanda salva, desça até o quadro **Pagamentos > Registrar pagamento**, à direita. Escolha a **Forma** (Dinheiro, PIX, Cartão de Débito, Cartão de Crédito ou Transferência), digite o **Valor (R$)** e, no cartão de crédito, o número de **Parcelas**. Clique em **Registrar**.

![Quadro Registrar pagamento com Forma PIX e valor 180,00](img/09-forma-de-pagamento.jpg)

*Forma: PIX. Valor (R$): 180,00. Parcelas: 1. O botão Registrar fica logo abaixo.*

<a id="passo-10"></a>
### 10. Confira que a comanda foi fechada

Quando o pagamento cobre todo o saldo, o sistema muda o **Status** para **Fechada** sozinho. Não é preciso clicar em mais nada. O pagamento aparece no quadro **Pagamentos**.

Se a cliente não pagou tudo e você quiser fechar assim mesmo, clique em **Fechar comanda**, no quadro Resumo. O sistema pergunta "Fechar com saldo devedor?". **Lançar dívida e fechar** fecha a comanda e passa o saldo para a conta da cliente como dívida. **Voltar e lançar pagamento** volta sem fechar.

![Comanda #275 fechada, com pagamento PIX de R$ 180,00 e saldo zerado](img/10-comanda-fechada.jpg)

*Aparece "Pagamento registrado.", o Status muda para Fechada e o Resumo mostra Pago R$ 180,00 e Saldo R$ 0,00. Em Pagamentos fica a linha "PIX — 21/12/2026 — R$ 180,00".*

<a id="conferir"></a>
## Como conferir a comanda fechada

<a id="passo-11"></a>
### 11. Volte à listagem

Clique em **Financeiro > Comandas**, filtre pela cliente e, se quiser, escolha **Status: Fechada**. Clique em **Buscar**. Para abrir a comanda de novo, use o lápis (**Editar**) na coluna Ações.

![Listagem filtrada mostrando a comanda #275 fechada](img/11-listagem-comanda-fechada.jpg)

*A comanda #275, de 21/12/2026, aparece com Total R$ 200,00, Desconto R$ 20,00, Saldo R$ 0,00, 1 pagamento e status Fechada. A coluna Total mostra o valor dos itens antes do desconto.*

<a id="observacoes"></a>
## Observações importantes

> [!WARNING]
> - A listagem abre filtrada do dia de hoje até 30 dias à frente. Para achar comandas antigas, mude a **Data início** antes de clicar em **Buscar**.
> - Sem uma cliente selecionada em **Cadastro do cliente**, a comanda fica "sem vínculo" e o saldo não é transferido para a conta da cliente.
> - O estoque do produto é baixado ao **salvar** a comanda, mesmo com ela ainda Aberta.
> - Quando o pagamento registrado cobre todo o saldo, a comanda é fechada automaticamente.
> - Fechar com saldo em aberto (**Lançar dívida e fechar**) lança o valor restante como dívida no cadastro da cliente.
> - O campo **Desconto (R$)** aceita só valor em reais. Para dar um desconto em porcentagem, calcule o valor antes.
