# Super App de Gestão de Contratos · I9TMG

Contratos, itens (EAP), boletins de medição, faturamento, recebimentos, custos e margem em um só lugar.
Esta entrega cobre a **Etapa 1 (fundação)** e a **Etapa 2 (BM)** do plano.

| Etapa | Escopo | Status |
|---|---|---|
| 1 · Fundação | Login, perfis, permissões no servidor, auditoria, cadastro de contrato e condição de pagamento, importação da EAP com prévia e conciliação | Entregue |
| 2 · BM | BM no app: grade de avanço, saldo, fluxo de aprovação, glosa, devolução, estorno, exportação Excel e impressão/PDF | Entregue (modelo padrão I9TMG; modelo Josapar aguarda o arquivo) |
| 3 · Faturamento e recebimentos | NF, alocação BM → NF, títulos, previsão de caixa | Próxima |
| 4 · Custos e margem | Orçamento, realizado, compromissos, EAC, agente de leitura da planilha de gastos | Próxima |

## Testar no seu computador (jeito rápido)

Instale o Python (python.org, marcando "Add python.exe to PATH") e dê dois cliques em `iniciar_teste.bat` (Windows) ou `iniciar_teste.command` (Mac). O navegador abre em http://127.0.0.1:8000 com dados fictícios.

## Rodar localmente (manual)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export DJANGO_DEBUG=1                                   # obrigatório fora de produção (Windows: set DJANGO_DEBUG=1)
python manage.py migrate
python manage.py seed_demo                              # dados FICTÍCIOS de demonstração
python manage.py runserver                              # http://127.0.0.1:8000
```

Sem `DJANGO_DEBUG=1` o app entende que está em produção e só inicia com `DJANGO_SECRET_KEY` forte (50+ caracteres) e `DJANGO_ALLOWED_HOSTS`. Em hospedagem (Render, Railway ou `DJANGO_AMBIENTE=producao`) `DJANGO_DEBUG=1` é recusado. Os testes (`python manage.py test`) rodam sem variáveis.

Usuários de demonstração (senha `demo1234`): `diretoria`, `gestor`, `pcp`, `obra`, `comercial`, `financeiro`, `suprimentos`.
Entre com perfis diferentes para ver o que cada um enxerga (ex.: `financeiro` não vê margem).

## Testes

```bash
python manage.py test                 # 69 testes: cálculo, BM, previsão, permissões, auditoria, segurança, concorrência
python -m unittest dominio.tests      # só as regras de cálculo (sem banco)
```

Testado em SQLite e PostgreSQL 16.

## Produção (resumo)

1. Copie `.env.example` para `.env` no servidor e preencha (chave, hosts, `DATABASE_URL` do Postgres). Nunca suba o `.env`.
2. `pip install -r requirements.txt && python manage.py migrate && python manage.py collectstatic --noinput`
3. `gunicorn superapp.wsgi --bind 0.0.0.0:$PORT`
4. Crie os usuários reais pelo `/admin/` e defina os perfis. **Não rode `seed_demo` em produção.**

Hospedagem sugerida: Render ou Railway (Postgres gerenciado + deploy pelo GitHub).

## Estrutura

```
superapp/      configuração (settings por variável de ambiente)
dominio/       regras de cálculo puras, sem Django (Decimal, arredondamento meio-para-cima)
core/          perfis, permissões, auditoria, dashboard, filtros de formato BR, seed_demo
contratos/     contrato, condição comercial, revisões, itens (EAP), importação, indicadores
medicoes/      BM, itens do BM, eventos, serviços do fluxo, exportação XLSX
templates/     telas (Django templates + HTMX)
static/        CSS (azul-marinho I9TMG), htmx, planilha de exemplo
docs/          PRD, decisões, modelo de dados, exemplos
```

## Regras que o sistema garante

- Medição acima do saldo é recusada (nada é gravado se um item falhar).
- BM aprovado é imutável; correção só por estorno do último BM, que abre nova revisão.
- Devolução do cliente abre nova revisão com os mesmos avanços.
- Um BM em andamento por contrato; edição simultânea detectada (versão).
- Valores do BM (medição, retenção, amortização, líquido) congelam na aprovação.
- Amortização nunca passa do saldo do adiantamento.
- Faturamento direto separado: itens marcados como "direto" e desconto direto no BM.
- Cada perfil só vê os contratos em que está; Diretoria vê todos. Margem só para Diretoria e Gestor.
- Toda alteração gravada na trilha de auditoria (antes/depois, quem, quando); a trilha não aceita edição nem exclusão.
- A IA não aprova nem lança nada financeiro; nenhum envio ao ERP (Omie) nesta versão.
