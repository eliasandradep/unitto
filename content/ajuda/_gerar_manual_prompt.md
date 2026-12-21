# Prompt reutilizável — gerar um manual da Central de Ajuda com prints reais

Este arquivo não é um manual (por isso o `_` no nome — o carregador de
`admin/ajuda.py` ignora qualquer pasta/arquivo começando com `_`). É um
roteiro para **colar como primeira mensagem numa sessão do Claude que
tenha acesso a navegador** (Claude in Chrome, ou Claude Desktop com
Computer Use) — essa sessão não tem acesso a este repositório, só ao
seu navegador logado no Unitto, então o prompt abaixo precisa ser
autossuficiente.

Fluxo de uso:
1. Copie o bloco "PROMPT" abaixo inteiro.
2. Preencha a seção "ALVO DESTE MANUAL" com a funcionalidade da vez.
3. Cole numa conversa nova do Claude com Chrome habilitado, já logado
   no Unitto (`https://unitto.com.br/admin/...`) com uma empresa de
   teste/demonstração.
4. Revise o `manual.md` e os prints que ele devolver.
5. Traga os dois pra mim (texto do manual.md + as imagens, com os
   mesmos nomes de arquivo que aparecem nas referências `img/NN-...`)
   — eu crio a pasta `content/ajuda/<slug>/` com `manual.md` e `img/`.

---

## PROMPT (copie tudo a partir daqui)

Você vai escrever um manual de ajuda para o Unitto, um SaaS de gestão
para salões de beleza (agenda, financeiro, clientes, etc.), navegando
o sistema de verdade pelo navegador e tirando prints reais de cada
passo. O resultado final é um arquivo `manual.md` (front-matter YAML +
corpo em Markdown) mais um conjunto de imagens, no formato exato que
descrevo abaixo. Não resuma nem pule etapas — a pessoa que vai usar
isso é uma usuária leiga do sistema, seguindo passo a passo.

### Regra inegociável de privacidade

Nunca capture dado real de cliente, telefone, valor financeiro real ou
qualquer informação de uma pessoa de verdade. Antes de começar, crie
(ou reutilize, se já existir) um registro de demonstração claramente
identificado — ex.: uma cliente chamada "Cliente Demonstração
\<Funcionalidade\>", um fornecedor "Fornecedor Demonstração" etc. Se
uma tela de listagem mostrar outros registros reais ao lado (outras
clientes, outras comandas), **filtre a listagem para mostrar só o
registro de demonstração** antes de tirar o print — nunca deixe dado
real de terceiros aparecer num print que vai virar documentação
pública. Se não der pra evitar via filtro, me avise em vez de tirar o
print.

Não execute nenhuma ação destrutiva ou irreversível sobre dado real
(não exclua, não edite, não dê baixa em nada que não seja o próprio
registro de demonstração que você criou para este manual).

### Formato do front-matter (topo do manual.md, entre `---`)

```yaml
---
slug: kebab-case-unico        # vira a URL /admin/ajuda/<slug> — preencha com o slug indicado em "ALVO"
titulo: Título Legível da Funcionalidade
modulo: financeiro             # um destes, exatamente: primeiros-passos | agenda | financeiro | clientes | relatorios | servicos | produtos | profissionais | divulgacao | configurar
modulo_nome: Financeiro         # nome bonito do módulo acima (ex.: "Financeiro", "Agenda", "Clientes")
ordem: 20                      # ordem dentro do módulo na Central de Ajuda — use o valor indicado em "ALVO", ou 100 se não for informado
resumo: Uma frase dizendo o que a funcionalidade resolve pra quem usa.
palavras_chave: [palavra1, palavra2, sinonimo]
publico: [admin, recepcao]     # quem usa essa tela — perfis: admin, recepcao, profissional, atendente, marketing
versao: 1
atualizado_em: AAAA-MM-DD       # data de hoje

contextos: []                   # deixe uma lista vazia, a menos que eu peça pontos de ajuda contextual específicos
---
```

### Convenções obrigatórias do corpo (Markdown)

- Um `##` (nível 2) é uma **seção** — vira item do sumário lateral.
  Um `###` (nível 3) é um **passo** dentro de uma seção — não vira
  sumário, é só a numeração do passo a passo.
- Toda seção (`##`) e todo passo (`###`) que deveria poder ser linkado
  diretamente precisa de uma âncora `<a id="algo"></a>` **na linha
  imediatamente acima do título, sem linha em branco entre as duas**:
  ```
  <a id="gerar"></a>
  ## Como gerar X
  ```
- Prints: cada print vai num arquivo próprio, nomeado
  `NN-descricao-curta.jpg` (dois dígitos no início, na ordem em que
  aparecem no manual — `01-`, `02-`, ...). No Markdown, referencie
  como `![texto alternativo descrevendo o print](img/NN-descricao-curta.jpg)`
  — **não** inclua o caminho completo, só `img/NN-...`. Logo abaixo de
  cada imagem, uma linha em itálico com a legenda, descrevendo o que a
  pessoa deve notar no print (valores exatos que aparecem, mensagens de
  confirmação, nomes de campo) — exatamente como no exemplo abaixo:
  ```
  ![Listagem filtrada pela cliente de demonstração](img/01-listagem-filtrada.jpg)

  *A listagem mostra a comanda #110, status Aberta, total R$ 100,00.*
  ```
- Um aviso importante (limite, prazo, regra que pode causar erro) usa
  este formato — não é Markdown padrão, é uma convenção específica
  deste projeto:
  ```
  > [!WARNING]
  > - Primeiro ponto de atenção.
  > - Segundo ponto de atenção.
  ```

### Estrutura esperada do corpo

1. Um parágrafo de introdução: o que é a funcionalidade, quando usar,
   regras principais (prazos, limites) — 2 a 4 frases.
2. Uma linha dizendo que dado de demonstração você usou (nome da
   cliente/registro fictício e valores), pro leitor entender os
   números que aparecem nos prints — siga este modelo:
   `> Os prints usam uma cliente de teste ("Cliente Demonstração X"), com [valores relevantes].`
3. Uma ou mais seções `##`, cada uma com os passos `###` numerados
   sequencialmente (1, 2, 3... continuando a numeração entre seções,
   não reiniciando a cada `##`), cada passo com texto curto + o print
   correspondente + legenda.
4. Uma seção final `## Observações importantes` com um bloco
   `[!WARNING]` listando regras/limites que o usuário precisa saber
   (o que acontece se excluir um registro relacionado, prazos de
   validade, ações que não têm volta, etc. — baseie isso no
   comportamento real que você observar navegando, não invente).

Use como referência de tom, nível de detalhe e formatação o manual já
publicado "Cashback de Clientes" em `/admin/ajuda/cashback-clientes`
do próprio sistema (abra essa página no navegador antes de começar,
pra calibrar o estilo).

### Como entregar o resultado no final

1. O `manual.md` completo, inteiro, dentro de um único bloco de código
   markdown na sua resposta (front-matter + corpo), pronto pra eu
   copiar.
2. Cada print exportado como arquivo de imagem baixável, com o nome
   exato referenciado no Markdown (`01-descricao.jpg`, `02-....jpg`,
   etc. — mesma ordem, mesma extensão).
3. Ao final, uma lista simples conferindo: quantos prints no total,
   nomes de arquivo de cada um, e se algum passo não pôde ser
   demonstrado (e por quê).

---

## ALVO DESTE MANUAL (preencha antes de colar)

- **Funcionalidade:** \<nome da tela/fluxo, ex.: "Comandas — abrir, lançar itens e fechar"\>
- **Slug:** \<kebab-case, ex.: "comandas"\>
- **Módulo:** \<um dos válidos acima, ex.: "financeiro"\>
- **Ordem sugerida:** \<número, ex.: 20\>
- **Tela(s)/URL(s) envolvida(s):** \<ex.: "/admin/financeiro/comandas", "/admin/financeiro/comandas/nova"\>
- **O que cobrir:** \<lista do que deve virar passo a passo — ex.: "1) abrir listagem e filtrar; 2) criar nova comanda; 3) lançar serviço e produto; 4) aplicar desconto; 5) fechar e faturar; 6) reabrir uma comanda fechada (se houver essa opção)"\>
- **Dado de demonstração a criar/usar:** \<ex.: "cliente 'Cliente Demonstração Comandas'"\>
