"""Manda um aviso pelo ntfy (celular e pulseira) depois que o Claude testou no carrinho.

Uso: python avisar.py "título" "mensagem" "link" [--urgente]
--urgente usa prioridade 5 (máxima): no app ntfy pode tocar mesmo no Não perturbe.
"""
import sys
import vigia

args = [a for a in sys.argv[1:] if a != "--urgente"]
titulo, mensagem = args[0], args[1]
link = args[2] if len(args) > 2 else ""
prioridade = 5 if "--urgente" in sys.argv else 4
vigia.notificar({"titulo": titulo, "mensagem": mensagem, "link": link, "prioridade": prioridade},
                vigia.ler_env())
vigia.log(f"AVISO ENVIADO (p{prioridade}) {titulo} | {mensagem}")
print("enviado")
