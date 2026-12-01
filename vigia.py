"""Vigia de cupons: lê os canais de promoção do Telegram e avisa quando sai algo útil.

Roda sozinho a cada 2 minutos pelo Agendador de Tarefas do Windows. Não usa a IA:
só baixa a página pública t.me/s/<canal>, que não precisa de login.

O que ele faz com cada post novo:
  1. Descarta se tiver algo de "ignorar" (cupom de 1ª compra, NuPay...).
  2. Vê se é de uma loja da config (Mercado Livre, Amazon, Shopee).
  3. Se for oferta de um item da lista do /promo com preço bom -> avisa.
  4. Se for cupom que economiza bastante num item da lista -> avisa.
Avisar = notificação no celular (ntfy) + uma linha em alertas.jsonl,
que a sessão do Claude vigia para testar o cupom no carrinho.

Uso:
  python vigia.py            roda uma vez (é o que o Agendador chama)
  python vigia.py --teste    mostra o que avisaria nos posts atuais, sem mandar nada
"""
import html
import json
import re
import sys
import time
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

PASTA = Path(__file__).resolve().parent
CONFIG = json.loads((PASTA / "config.json").read_text(encoding="utf-8"))
ESTADO = PASTA / "estado.json"
ALERTAS = PASTA / "alertas.jsonl"
LOG = PASTA / "vigia.log"
OFERTAS = PASTA.parent / "Comparador-AC" / "ofertas_lojas.json"  # gravado pelo comparador a cada 10 min
FORTALEZA = timezone(timedelta(hours=-3))

if sys.stdout:  # com pythonw não existe console
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# ------------------------------------------------------------------ utilidades

def log(msg):
    linha = f"{datetime.now(FORTALEZA):%d/%m %H:%M:%S} {msg}"
    if sys.stdout:
        print(linha)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(linha + "\n")


def ler_env():
    env = {}
    arq = PASTA / ".env"
    if arq.exists():
        for linha in arq.read_text(encoding="utf-8").splitlines():
            if "=" in linha and not linha.startswith("#"):
                k, v = linha.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def baixar(url, tentativas=3):
    """Tenta de novo quando o Telegram demora ou derruba a conexão (falha passageira)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for n in range(tentativas):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        except OSError:  # timeout, handshake, conexão cancelada (URLError é OSError)
            if n == tentativas - 1:
                raise
            time.sleep(3 * (n + 1))


def normalizar(texto):
    """Minúsculo, sem acento, '12.000' -> '12000', hífen vira espaço."""
    t = unicodedata.normalize("NFKD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"(\d)\.(\d{3})", r"\1\2", t)
    return re.sub(r"[-/]", " ", t)


def valor(texto):
    """'1.749,90' -> 1749.9"""
    t = texto.strip()
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


def brl(v):
    return f"R${v:,.0f}".replace(",", ".")


# ------------------------------------------------------------------ lista do /promo

def ler_lista():
    """Lê os itens de lista.md: '- **nome** | termos | precisa | evitar | preço bom'."""
    itens = []
    for linha in Path(CONFIG["lista"]).read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*-\s*\*\*(.+?)\*\*\s*\|(.*)", linha)
        if not m:
            continue
        partes = [p.strip() for p in m.group(2).split("|")]
        partes += [""] * (4 - len(partes))
        termos, precisa, evitar, preco = partes[:4]
        p = re.search(r"R\$\s*([\d\.,]+)", preco)
        itens.append({
            "nome": m.group(1),
            "termos": [normalizar(t).split() for t in termos.split(",") if t.strip()],
            "so_frio": "so frio" in normalizar(precisa),
            "evitar": [normalizar(e).strip() for e in re.split(r"[,/]", evitar) if e.strip()],
            "preco_bom": valor(p.group(1)) if p else None,
            "frete": CONFIG["frete_estimado"].get(m.group(1), 0),
        })
    return itens


def item_do_post(texto_norm, itens):
    """Devolve o item da lista que o post anuncia (ou None)."""
    for it in itens:
        if not any(all(p in texto_norm for p in termo) for termo in it["termos"]):
            continue
        if any(e and e in texto_norm for e in it["evitar"]):
            continue
        if it["so_frio"] and "quente" in texto_norm:
            continue
        return it
    return None


# ------------------------------------------------------------------ leitura dos posts

def posts_do_canal(canal):
    pagina = baixar(f"https://t.me/s/{canal}")
    for bloco in re.split(r'(?=<div class="tgme_widget_message_wrap)', pagina)[1:]:
        ident = re.search(r'data-post="[^/]+/(\d+)"', bloco)
        corpo = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', bloco, re.S)
        quando = re.search(r'<time datetime="([^"]+)"', bloco)
        if not (ident and corpo):
            continue
        bruto = re.sub(r"<br\s*/?>", "\n", corpo.group(1))
        links = re.findall(r'<a href="(https?://[^"]+)"', bruto)
        texto = html.unescape(re.sub(r"<[^>]+>", "", bruto))
        yield {
            "canal": canal,
            "id": int(ident.group(1)),
            "url": f"https://t.me/{canal}/{ident.group(1)}",
            "hora": datetime.fromisoformat(quando.group(1)).astimezone(FORTALEZA) if quando else None,
            "texto": texto,
            "links": links,
        }


def loja_do_post(post):
    alvo = normalizar(post["texto"] + " " + " ".join(post["links"]))
    for loja, chaves in CONFIG["lojas"].items():
        if any(k in alvo for k in chaves):
            return loja
    return None


CODIGO = re.compile(r"\b(?=[A-Z0-9]*[A-Z])[A-Z0-9]{5,20}\b")


def cupons_do_post(texto):
    """Acha os códigos e, para cada um, o desconto escrito antes dele.

    Exemplos que ele entende:
      '10% OFF acima de R$ 199 / CUPOM: OFFSEMPREML'
      'R$ 200 OFF em R$ 1599: TECH1911'
      '30% OFF a partir de R$1, limitado a R$500 OFF / cupom: MAISCUPONS30'
    """
    cupons = []
    inicio = 0
    for m in re.finditer(r"(?:cupom\s*:?\s*|:\s*)([A-Z0-9]{5,20})\b", texto, re.I):
        codigo = m.group(1)
        colado = texto[m.start(1) - 5:m.start(1)]
        if colado.lower() == "cupom" and len(codigo) <= 15:
            codigo = colado + codigo  # código que começa com CUPOM, ex.: CUPOM100OFF
        if not CODIGO.fullmatch(codigo) or codigo.isdigit():
            inicio = m.end()
            continue
        trecho = texto[inicio:m.start()]
        inicio = m.end()
        pct = re.search(r"(\d{1,2})\s*%\s*off", trecho, re.I)
        fixo = re.search(r"R\$\s*([\d\.,]+)\s*(?:de desconto\s*)?off|ganhe R\$\s*([\d\.,]+)", trecho, re.I)
        minimo = re.search(r"(?:acima de|a partir de|em compras acima de|\bem)\s*R\$\s*([\d\.,]+)", trecho, re.I)
        limite = re.search(r"(?:limitad[oa] a|limite(?: de)?)\s*R\$\s*([\d\.,]+)", trecho, re.I)
        cupons.append({
            "codigo": codigo,
            "pct": int(pct.group(1)) if pct else None,
            "fixo": valor(fixo.group(1) or fixo.group(2)) if fixo and not pct else None,
            "minimo": valor(minimo.group(1)) if minimo else 0,
            "limite": valor(limite.group(1)) if limite else None,
        })
    return cupons


def economia(cupom, preco):
    """Quanto o cupom tira de um item desse preço. Cupom de % sem limite escrito
    conta o desconto cheio, mas só passa se tiver pct_minimo_sem_limite (ver avaliar)."""
    if cupom["minimo"] and preco < cupom["minimo"]:
        return 0
    if cupom["fixo"]:
        return cupom["fixo"]
    if cupom["pct"]:
        e = preco * cupom["pct"] / 100
        return min(e, cupom["limite"]) if cupom["limite"] else e
    return 0


def cupom_serve(cupom):
    """Descarta cupom de categoria que não interessa e % baixo sem limite escrito."""
    if any(c in cupom["codigo"].upper() for c in CONFIG["categorias_fora"]):
        return False
    if cupom["pct"] and not cupom["limite"]:
        if CONFIG.get("ignorar_pct_sem_limite", True) or cupom["pct"] < CONFIG["pct_minimo_sem_limite"]:
            return False  # % sem limite escrito: o desconto real é incerto (ELETRO2211 era só R$100)
    return True


def preco_do_post(texto):
    """Preço da oferta: 'por 1.749', '- R$1749', 'R$ 2.239 no Pix'. Ignora o 'De R$...'."""
    sem_de = re.sub(r"\bde\s*R\$\s*[\d\.,]+", "", texto, flags=re.I)
    sem_off = re.sub(r"R\$\s*[\d\.,]+\s*off|(?:acima de|a partir de|em|limitad[oa] a)\s*R\$\s*[\d\.,]+", "", sem_de, flags=re.I)
    m = re.search(r"\bpor\s*(?:R\$\s*)?([\d\.,]+)|R\$\s*([\d\.,]+)", sem_off, re.I)
    if not m:
        return None
    v = valor(m.group(1) or m.group(2))
    return v if v and v > 1 else None


# ------------------------------------------------------------------ cupom + preço do comparador

def ofertas_da_loja(loja):
    """Aparelhos que o comparador achou nessa loja (vazio se o arquivo estiver velho ou faltar)."""
    try:
        d = json.loads(OFERTAS.read_text(encoding="utf-8"))
        gerado = datetime.fromisoformat(d["gerado"])
    except Exception:
        return []
    if datetime.now() - gerado > timedelta(hours=CONFIG.get("ofertas_max_horas", 3)):
        return []
    return [o for o in d["ofertas"] if o["loja_cupom"] == loja]


def melhor_combinacao(cupons, loja, so_pix, acima_de=None):
    """O aparelho que fica mais barato com algum dos cupons: (total, economia, cupom, oferta) ou None.

    Cupom de % sem limite escrito conta no máximo limite_presumido (o limite real costuma ser R$50 a R$200).
    acima_de: só aparelhos que sem o cupom passam desse total (o cupom é o que faz caber no preço bom)."""
    melhor = None
    for c in cupons:
        if not cupom_serve(c):
            continue
        for o in ofertas_da_loja(loja):
            base = o["preco"] if so_pix else o["cartao"]
            if acima_de is not None and base + o["frete"] <= acima_de:
                continue  # já cabia sem cupom: o comparador avisa esse sozinho
            e = economia(c, base)
            if c["pct"] and not c["limite"] and CONFIG.get("limite_presumido"):
                e = min(e, CONFIG["limite_presumido"])
            if not e:
                continue
            total = base - e + o["frete"]
            if melhor is None or total < melhor[0]:
                melhor = (total, e, c, o)
    return melhor


# ------------------------------------------------------------------ decisão

def avaliar(post, itens):
    """Devolve um alerta (dict) ou None."""
    norm = normalizar(post["texto"])
    if any(normalizar(i) in norm for i in CONFIG["ignorar"]):
        return None
    loja = loja_do_post(post)
    if not loja:
        return None
    cupons = cupons_do_post(post["texto"])
    pix = " (Pix)" if "pix" in norm else ""
    link = next((l for l in post["links"] if "t.me/" not in l), post["url"])

    # 1) oferta de um item da lista
    it = item_do_post(norm, itens)
    preco = preco_do_post(post["texto"])
    if it and preco and it["preco_bom"]:
        total = preco + it["frete"]
        if total <= it["preco_bom"] * CONFIG["folga_preco"]:
            cod = ", ".join(c["codigo"] for c in cupons) or "sem código"
            faixa = CONFIG.get("faixa_frete", {}).get(it["nome"])
            frete_txt = f"frete {faixa} conforme a loja, conferir" if faixa else f"frete ~{brl(it['frete'])}"
            return {"tipo": "oferta", "item": it["nome"], "loja": loja, "preco": preco,
                    "total_estimado": total, "cupons": [c["codigo"] for c in cupons], "link": link,
                    "titulo": f"{it['nome']}: {brl(preco)} ({loja}){pix}",
                    "mensagem": f"{brl(preco)} + {frete_txt}. Cupom: {cod}"}
        return None

    # 2) cupom + aparelho que o comparador achou na mesma loja
    alvo = next((i for i in itens if i["nome"] == CONFIG.get("item_comparador")), None)
    teto = alvo["preco_bom"] if alvo else None
    combo = melhor_combinacao(cupons, loja, bool(pix)) if teto else None
    destrava = melhor_combinacao(cupons, loja, bool(pix), acima_de=teto) if teto else None
    if destrava and destrava[0] <= teto:
        total, e, c, o = destrava
        sem_limite = " (limite não informado)" if c["pct"] and not c["limite"] else ""
        forma = "no Pix" if pix else "no cartão"
        return {"tipo": "cupom+oferta", "item": alvo["nome"], "loja": loja, "economia": round(e),
                "total_estimado": round(total), "cupons": [c["codigo"]], "link": o["url"],
                "link_cupom": link, "produto": o["titulo"], "prioridade": 5,
                "titulo": f"{c['codigo']}: {o['marca']} ~{brl(total)} {forma} ({loja})",
                "mensagem": f"{o['titulo'][:90]} ({o['vendedor']}): {brl(o['preco'] if pix else o['cartao'])} "
                            f"- {brl(e)}{sem_limite} + frete ~{brl(o['frete'])} = ~{brl(total)} {forma}. "
                            f"Conferir se o cupom vale nesse produto e o prazo."}

    # 3) cupom solto que vale para algum item da lista
    melhores = []
    for c in cupons:
        if not cupom_serve(c):
            continue
        for it in itens:
            if not it["preco_bom"]:
                continue
            e = economia(c, it["preco_bom"])
            if pix and e < CONFIG.get("pix_economia_minima", 200):
                continue
            if e >= it["preco_bom"] * CONFIG["economia_minima_pct"] / 100:
                melhores.append((e, c, it))
    if not melhores:
        return None
    # código de categoria que combina (ELETRO, TECH...) vem primeiro, depois o que economiza mais
    boa = lambda cod: any(b in cod.upper() for b in CONFIG.get("categorias_boas", []))
    melhores.sort(key=lambda x: (not boa(x[1]["codigo"]), -x[0]))
    e, c, it = melhores[0]
    desc = f"{c['pct']}% OFF" if c["pct"] else f"{brl(c['fixo'])} OFF"
    if c["minimo"]:
        desc += f" acima de {brl(c['minimo'])}"
    if c["limite"]:
        desc += f" (até {brl(c['limite'])})"
        quanto = f"economiza ~{brl(e)}"
    elif c["pct"]:
        quanto = f"economiza até ~{brl(e)} (limite não informado, conferir)"
    else:
        quanto = f"economiza ~{brl(e)}"
    codigos = list(dict.fromkeys(x[1]["codigo"] for x in melhores))
    outros = f" Outros: {', '.join(codigos[1:4])}." if len(codigos) > 1 else ""
    if combo:
        fica = "dentro do" if combo[0] <= teto else "passa do"
        outros += f" Melhor aparelho com ele: ~{brl(combo[0])} ({combo[3]['marca']}), {fica} preço bom."
    return {"tipo": "cupom", "item": it["nome"], "loja": loja, "economia": round(e),
            "cupons": codigos, "link": link, "prioridade": 3,
            "titulo": f"Cupom {loja}: {c['codigo']}{pix}",
            "mensagem": f"{desc}. No {it['nome']} {quanto}.{outros}"}


# ------------------------------------------------------------------ envio

def notificar(alerta, env):
    topico = env.get("NTFY_TOPICO")
    if not topico:
        log("sem NTFY_TOPICO no .env; notificação não enviada")
        return
    corpo = json.dumps({"topic": topico, "title": alerta["titulo"], "message": alerta["mensagem"],
                        "click": alerta["link"], "priority": alerta.get("prioridade", 4),
                        "tags": ["moneybag"]}).encode()
    req = urllib.request.Request(CONFIG["ntfy_servidor"], data=corpo,
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).read()


def main():
    teste = "--teste" in sys.argv
    env = ler_env()
    itens = ler_lista()
    estado = json.loads(ESTADO.read_text(encoding="utf-8")) if ESTADO.exists() else {}
    ultimos = estado.setdefault("ultimo_id", {})
    codigos = estado.setdefault("codigos_avisados", {})
    agora = datetime.now(FORTALEZA)
    limite = agora - timedelta(days=CONFIG["dias_lembrar_codigo"])
    for k in [k for k, v in codigos.items() if datetime.fromisoformat(v) < limite]:
        del codigos[k]

    for canal in CONFIG["canais_telegram"]:
        try:
            posts = list(posts_do_canal(canal))
        except Exception as e:  # um canal fora do ar não para os outros
            log(f"{canal}: falhou ({e})")
            continue
        primeira_vez = canal not in ultimos
        visto = ultimos.get(canal, 0)
        for post in posts:
            if not teste and (primeira_vez or post["id"] <= visto):
                continue  # na 1ª vez só marca o que já existe, para não lotar o celular
            alerta = avaliar(post, itens)
            if not alerta:
                continue
            chave = f"{alerta['loja']}:{alerta['item']}:{','.join(alerta['cupons']) or alerta.get('preco')}"
            if chave in codigos and not teste:
                continue  # outro canal já postou o mesmo
            alerta.update({"canal": canal, "post": post["url"],
                           "hora_post": post["hora"].strftime("%d/%m %H:%M") if post["hora"] else "",
                           "detectado": agora.strftime("%d/%m %H:%M")})
            if teste:
                print(f"[{alerta['hora_post']} {canal}] {alerta['titulo']} | {alerta['mensagem']}")
                continue
            codigos[chave] = agora.isoformat()
            log(f"ALERTA {alerta['titulo']} | {alerta['mensagem']}")
            with ALERTAS.open("a", encoding="utf-8") as f:
                f.write(json.dumps(alerta, ensure_ascii=False) + "\n")
            if not CONFIG.get("ntfy_direto", True):
                continue  # o Claude testa no carrinho e só ele avisa (avisar.py)
            try:
                notificar(alerta, env)
            except Exception as e:
                log(f"ntfy falhou ({e})")
        if posts:
            ultimos[canal] = max(visto, max(p["id"] for p in posts))

    if not teste:
        ESTADO.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"erro geral: {e!r}")
        raise
