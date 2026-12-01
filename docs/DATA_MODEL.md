# Modelo de dados (Etapas 1 e 2)

```
Organizacao 1─* PerfilUsuario *─1 User          (perfis: lista de Perfil)
Organizacao 1─* Cliente 1─* Contrato
Contrato 1─1 CondicaoComercial                  (prazo, dias de pagamento, adiantamento, amortização, retenção)
Contrato 1─* ContratoMembro *─1 User            (quem enxerga o contrato)
Contrato 1─* ContratoRevisao 1─* ItemContrato   (EAP; pai/filhos; folhas são mediáveis)
Contrato 1─* BM 1─* BMItem *─1 ItemContrato
BM 1─* BMEvento                                 (cada mudança de status)
BM 0─1 BM (origem)                              (revisão criada por devolução ou estorno)
AuditLog                                        (antes/depois de toda alteração; só inserção)
```

## Campos principais

| Tabela | Campos | Observação |
|---|---|---|
| Contrato | código, título, cliente, pedido de compra, responsável, valor bruto/líquido, custo orçado, status, modelo de BM | modelo de BM: padrão I9TMG, do cliente, ou não usa |
| CondicaoComercial | prazo_dias, dias_pagamento (0=seg … 6=dom), valor_adiantamento, pct_amortizacao, pct_retencao, base_retencao, regra_faturamento_direto, confirmada | premissa obrigatória do contrato |
| ContratoRevisao | número, origem (baseline/aditivo), valor_total, diferenca_comercial, justificativa, aprovada | só uma aprovada (vigente) |
| ItemContrato | código, descrição, unidade, quantidade, preço unitário, valor, critério (quantidade/percentual), vínculo (próprio/direto/misto), pai, nível, ordem | Decimal 15,2 (R$) e 15,4 (quantidade) |
| BM | número, revisão, competência, período, status, desconto_direto, versão, medicao_aprovada, retencao, amortizacao, liquido | valores congelados na aprovação |
| BMItem | medida_atual, valor_atual, medida_aceita, valor_aceito, glosa | anterior = soma dos BMs aprovados de número menor |
| BMEvento | de_status, para_status, usuário, quando, comentário | linha do tempo do BM |
| AuditLog | quando, usuário, tabela, registro, ação, antes, depois, contrato_id, lote, origem | não pode ser alterado nem apagado; `lote` agrupa a operação (requisição ou comando); `origem` diz a tela, o admin ou o comando; ações: criar, alterar, excluir, login, login_falhou, logout |

## Status do BM

`rascunho → revisao → enviado → aprovado | parcial (com glosa) → liberado`
`enviado → devolvido` (abre revisão) · `aprovado | parcial | liberado → estornado` (só o último; abre revisão)

Restrição no banco `bm_um_aberto_por_contrato`: no máximo um BM em rascunho, revisão ou enviado por contrato.
NF (lançamento faturado) só pode ser ligada a BM liberado.

## Cálculo do BM

```
medição            = Σ valor aceito dos itens (ou proposto, antes da aprovação)
retenção           = % retenção × base (medição total ou só itens próprios)
amortização        = mín(% amortização × medição, saldo do adiantamento)
líquido da NF      = medição − desconto direto − retenção − amortização
```
