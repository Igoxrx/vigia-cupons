# Vigia de Cupons

Script em Python que lê canais públicos de promoção do Telegram a cada 2 minutos e manda uma notificação no celular (pelo [ntfy](https://ntfy.sh)) quando sai um cupom ou uma oferta que serve para algo da sua lista de compras. Não usa IA: são regras simples sobre o texto dos posts.

## Como funciona

1. O Agendador de Tarefas do Windows roda `vigia.py` a cada 2 minutos, com `pythonw` (sem abrir janela).
2. O script lê a página pública de cada canal (`t.me/s/<canal>`) e pega só os posts novos desde a última vez.
3. Cada post passa por três perguntas:
   - **É oferta de um item da lista?** Avisa se o preço + o frete estimado ficar até 10% acima do "preço bom" do item.
   - **É um cupom que economiza bastante num item da lista?** Avisa se economizar pelo menos 5% do preço bom.
   - **É cupom de % sem limite escrito?** Avisa se for de 10% ou mais, com "limite não informado, conferir".
4. Descarta o que não serve: cupom de primeira compra, de assinatura (Prime, NuPay...) e de categorias fora do interesse (saúde, veículos, obra...).
5. O aviso vai para o celular pelo ntfy e vira uma linha em `alertas.jsonl`.

## Instalar

```powershell
copy config.exemplo.json config.json
```

1. Em `config.json`, ajuste os canais, as lojas e o caminho da lista (`lista`).
2. Crie um arquivo `.env` com `NTFY_TOPICO=um-nome-aleatorio` e assine esse tópico no app ntfy do celular.
3. Escreva a lista de compras em Markdown, um item por linha:

```
- **Ar-condicionado 12000** | ar condicionado, split 12000 | inverter | janela, portátil | 1900
```

(nome | termos que identificam o produto | termos obrigatórios | termos que tiram | preço bom)

## Usar

```powershell
python vigia.py --teste
```

Mostra o que ele avisaria com os posts que estão nos canais agora, sem mandar nada.

Para rodar sozinho, crie uma tarefa no Agendador que execute `pythonw vigia.py` a cada 2 minutos.

## Limites

- O frete é só uma estimativa. O valor real só aparece no carrinho.
- Cupom de "produtos selecionados" também gera aviso. Só o carrinho mostra se ele vale.
- Só lê canais públicos do Telegram. Perfis que postam só no X ou no WhatsApp ficam de fora.

## Tecnologias

Python (biblioteca padrão), Telegram (páginas públicas), ntfy, Agendador de Tarefas do Windows.
