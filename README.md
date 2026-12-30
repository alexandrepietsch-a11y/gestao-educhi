# Gestão Educhi

Sistema web da Educhi E.A.S. (Paraguai) para controlar estoque, vendas e contas a receber.
As telas são em espanhol; este guia é em português.

## O que já funciona

- **Acesso** com usuário e senha, em três perfis: administrador (Milton), completo e restrito.
  O perfil restrito não vê custos nem lucro e não muda o preço na venda.
- **Produtos** com presentações (1 litro, 5 litros...), cada uma com código, preço, mínimo, máximo e saldo próprios.
- **Estoque**: entrada de mercadoria, saída de material para cliente (incluído no contrato), ajuste após contagem
  e histórico de movimentos de cada produto.
- **Vendas** à vista ou a prazo (30 dias), com vendedor e comissão, e **pedido numerado impresso em 3 vias**.
- **Clientes e fornecedores**, com o histórico de compras por mês e por ano.
- **Contratos de serviço**: valor fixo mensal, cobrança gerada sozinha todo mês com 10% de IVA,
  reajuste anual com percentual geral ajustável por contrato, e encerramento.
- **Contas a receber** (vendas a prazo e mensalidades) e **contas a pagar** (todas as despesas, por categoria).
- **Veículos**: abastecimento com km anterior, km atual e litros; consumo médio (km por litro) e custo por km,
  somando combustível, manutenção e troca de óleo; último óleo trocado e km rodados desde então.
- **Comissões**: relatório por vendedor e por mês, e baixa quando são pagas.
- **Relatórios**: vendas, lucro e IVA; compras por cliente e por fornecedor; material entregue a clientes;
  despesas por veículo; resumo de contas; estoque atual a preço de custo.
- **Importação por planilha** (Excel ou CSV) de produtos e de contratos, com planilha modelo para baixar.

## Regras principais

- Preço de venda, mínimo, máximo e custo são digitados e mostrados **com IVA**. O pedido separa
  subtotal sem IVA, IVA 10% e total.
- Abaixo do preço mínimo o sistema não vende, para ninguém. Acima do máximo, só avisa.
- Sem saldo, o sistema não vende nem dá saída.
- O custo é o da última compra. O perfil restrito dá entrada só da quantidade; o perfil completo informa o custo depois
  (tela "Entradas sin costo").
- Lucro de uma venda = preço sem IVA menos custo sem IVA, vezes a quantidade.
- A comissão é um percentual do total com IVA, definido no cadastro de cada vendedor.
- Cancelar uma venda devolve o estoque e apaga a conta a receber; a venda fica registrada como anulada.
- Contrato: o valor cadastrado é sem IVA. O serviço de um mês gera uma conta que vence no dia fixo do contrato,
  no mês seguinte. O reajuste vale a partir do mês seguinte; contas já geradas não mudam.
- Contratos não geram comissão.
- Compras de mercadoria entram em contas a pagar quando alguém as lança lá; a entrada de estoque não cria a conta sozinha.
- Planilha: se uma linha tem erro, nada é gravado. Códigos de produto que já existem são pulados.

## Logo no pedido

Salve o logo como `core/static/core/logo.png`. Enquanto o arquivo não existir, o pedido mostra um espaço provisório.

## Testar no próprio computador

Precisa do Python 3.12 ou mais novo.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export EDUCHI_DEBUG=1
python manage.py migrate
python manage.py demo        # dados fictícios: usuários milton e rosa, senha educhi123
python manage.py runserver
```

Depois abra http://127.0.0.1:8000. Para rodar os testes automáticos: `python manage.py test`.

## Colocar na VPS (ainda não foi feito)

O roteiro completo está em [docs/INSTALACAO.md](docs/INSTALACAO.md). Ele começa por uma consulta somente
leitura da VPS (`deploy/consulta.sh`), pede um snapshot antes de qualquer alteração e explica como desfazer.

O sistema roda em contêineres Docker separados, com banco de dados próprio e limites de memória,
processador e disco, para não interferir no site e nas automações que já estão na VPS.
O endereço fica no arquivo `.env` e pode ser trocado depois sem mexer nos dados.

## Organização do código

- `core/models.py`: os dados (produtos, vendas, movimentos, contas).
- `core/services.py`: as regras de negócio. Tudo que mexe em estoque ou dinheiro passa por aqui.
- `core/views.py` e `core/templates/`: as telas.
- `core/tests.py`: testes automáticos das regras.
