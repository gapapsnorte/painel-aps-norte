"""Aba PIS: números da tela = dados (recalculados aqui a partir dos brutos e da lotação, sem passar pelo montar), sem nome na parte
aberta, quem conduz só com a senha, descida por unidade, link, celular, modo escuro e console sem erro. Nunca imprime nomes.
Uso: python -X utf8 testes/testar_pis.py"""
import json, pathlib, re, sys, unicodedata
from collections import defaultdict
from playwright.sync_api import sync_playwright
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _entrar import entrar, esperar

RAIZ = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "coleta"))
from comum import PIS_AGL_7, PIS_OUTRAS

URL = (RAIZ / "site" / "index.html").as_uri()
le = lambda c: json.load(open(RAIZ / c, encoding="utf-8"))
P = le("dados/painel.json"); ref = le("coleta/referencia.json"); bruto = le("dados/brutos/pis_coletivas.json")
ULT = P["ultimo_mes_completo"]; IU = P["meses"].index(ULT); M12 = P["meses"][max(IU - 11, 0):IU + 1]
SETE = {n for n, _ in PIS_AGL_7}
UBS = {c for c, u in ref["ubs"].items() if (u["nome_rh"] or "").startswith("UBS")}
EQS = {i: e for i, e in ref["equipes"].items() if e["cnes"] in UBS}
for r in bruto:
    r["cnes"] = str(r["cnes"]).zfill(7); r["ine"] = str(r["ine"]).zfill(10) if str(r["ine"]).isdigit() else ""
    r["participantes"] = r["participantes"] or 0
J = [r for r in bruto if r["compt"] in M12]
falhas, erros = [], []


def conf(nome, ok, det=""):
    print(("OK   " if ok else "FALHA"), nome, ("| " + str(det)) if det != "" else "")
    if not ok: falhas.append(nome)


def fmt(n): return f"{n:,}".replace(",", ".")
def num(t): return int(re.sub(r"\D", "", t) or 0)
def norm(s): return re.sub(r"[^A-Z]", "", unicodedata.normalize("NFD", str(s or "")).upper())
def com_reg(ines, mes): return len({r["ine"] for r in bruto if r["compt"] == mes and r["proc"] in SETE and r["ine"] in ines})
def pct(n, d): return f"{int(n / d * 100 + 0.5)}%" if d else "–"


def nova(nav, larg=1280, alt=900, hash_="", **kw):
    pg = nav.new_page(viewport={"width": larg, "height": alt}, **kw)
    pg.on("console", lambda m: erros.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    pg.on("pageerror", lambda e: erros.append(f"pageerror: {e}"))
    pg.goto(URL + hash_); pg.wait_for_selector("#arvore details.g", state="attached")
    return pg


def cartao(pg, i): return pg.inner_text(f"#pis-c-{i} b")
def linhas(pg, sel): return pg.eval_on_selector_all(sel, "l => l.map(r => [...r.cells].map(c => c.textContent.trim()))")
def sem_rolagem(pg): return pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1


# ---- arquivos abertos: só agregados, nenhum nome de quem registrou PIS
nomes = {norm(r["nome"]) for r in bruto if r["nome"] and " " in r["nome"]}
nomes = {n for n in nomes if len(n) >= 10}
for arq in ("painel.js", "index.html"):
    t = norm((RAIZ / "site" / arq).read_text("utf-8"))
    conf(f"site/{arq} sem nome de quem registrou PIS", not any(n in t for n in nomes), f"{len(nomes)} nomes conferidos")
conf("bloco aberto só tem agregados", set(P["pis"]) == {"procs", "linhas", "eqs", "fora"} and all(len(x) == 6 for x in P["pis"]["linhas"]))

with sync_playwright() as p:
    nav = p.chromium.launch(channel="chrome", headless=True)
    pg = nova(nav)
    conf("a aba PIS existe e a página abre nela", pg.locator("#aba-pis").is_visible())
    pg.click("#aba-pis"); pg.wait_for_selector("#pis-vol table")
    conf("aba marcada, barra de indicador só com Período", pg.get_attribute("#aba-pis", "aria-selected") == "true" and pg.locator("#sel-per").is_visible() and not pg.locator("#sel-ind").is_visible())

    # ---- Região
    reg = [r for r in J if r["cnes"] in UBS]; fora = [r for r in J if r["cnes"] not in UBS]
    conf("Região: atividades em 12 meses", num(cartao(pg, "ativ")) == sum(r["n"] for r in reg), cartao(pg, "ativ"))
    conf("Região: participações em 12 meses", num(cartao(pg, "part")) == sum(r["participantes"] for r in reg), cartao(pg, "part"))
    conf("Região: sem equipe contado à parte", num(cartao(pg, "sem")) == sum(r["n"] for r in reg if not r["ine"]), cartao(pg, "sem"))
    conf("Região: fora das UBS à parte", num(cartao(pg, "fora")) == sum(r["n"] for r in fora), cartao(pg, "fora"))
    com = com_reg(set(EQS), ULT)
    conf("Região: % de equipes com registro no último mês fechado", cartao(pg, "eq") == pct(com, len(EQS)) and f"({com} de {len(EQS)})" in pg.inner_text("#pis-c-eq"), pg.inner_text("#pis-c-eq").replace("\n", " "))
    por_tipo = {t: sum(1 for e in EQS.values() if e["tipo"] == t) for t in ("eSF", "eSB", "eMulti", "eCR")}
    conf("a regra na tela diz o critério, as metas e os tipos do denominador", all(x in pg.inner_text("#pis-regra") for x in ["30%", "60%", "pelo menos 1 atividade", "não decide"] + [f"{n} {t}" for t, n in por_tipo.items() if n]))
    tab = {l[0]: l for l in linhas(pg, "#pis-prat tbody tr[data-p]")}
    certo = all(num(tab[rot][1]) == sum(r["n"] for r in reg if r["proc"] == n) and num(tab[rot][2]) == sum(r["participantes"] for r in reg if r["proc"] == n)
                and num(tab[rot][6]) == sum(r["n"] for r in fora if r["proc"] == n) for n, rot in PIS_AGL_7 + PIS_OUTRAS)
    conf("práticas: 15 linhas, atividades e participações = dados (UBS e fora)", len(tab) == 15 and certo)
    conf("práticas: as 7 do Indicador 003 vêm primeiro", [l[0] for l in linhas(pg, "#pis-prat tbody tr[data-p]")][:7] == [r for _, r in PIS_AGL_7])
    meses = linhas(pg, "#pis-ind > .rolagem tr.dest")[0]
    conf("Região: equipes com registro em cada um dos 12 meses", [num(x) for x in meses[2:14]] == [com_reg(set(EQS), m) for m in M12], meses[2:14])
    pg.click("#pis-ind details summary")
    conf("equipe por equipe: uma linha por equipe do denominador", pg.locator("#pis-ind details tbody tr").count() == len(EQS), len(EQS))
    pg.select_option("#pis-tipo", "eSF"); pg.wait_for_timeout(200)
    esf = {i for i, e in EQS.items() if e["tipo"] == "eSF"}
    conf("denominador só eSF", cartao(pg, "eq") == pct(com_reg(esf, ULT), len(esf)) and f"de {len(esf)})" in pg.inner_text("#pis-c-eq"), pg.inner_text("#pis-c-eq").replace("\n", " "))
    pg.select_option("#pis-tipo", "")
    # ordenar pelo cabeçalho
    pg.click("#pis-vol thead th:nth-child(2)"); pg.click("#pis-vol thead th:nth-child(2)"); pg.wait_for_timeout(100)
    v = [num(l[1]) for l in linhas(pg, "#pis-vol tbody tr") if len(l) > 2 and l[0].startswith("GSAP")]
    conf("tabela de volume ordena pelo cabeçalho (decrescente)", v == sorted(v, reverse=True) and len(v) > 5)
    pg.screenshot(path=str(RAIZ / "testes" / "shot_pis.png"), full_page=True)

    # ---- descida: GSAP > UBS > equipe (UBS com mais registros)
    cont = defaultdict(int)
    for r in reg:
        if r["ine"] in EQS and EQS[r["ine"]]["cnes"] == r["cnes"] and r["proc"] in SETE: cont[r["cnes"]] += r["n"]
    cnes = max(cont, key=cont.get)
    gi, ui, gnome = pg.evaluate(f"(() => {{ for (const [gi, g] of P.gsaps.entries()) {{ const ui = g.ubs.findIndex(u => u.cnes === '{cnes}'); if (ui >= 0) return [gi, ui, g.nome]; }} }})()")
    g_cnes = set(pg.evaluate(f"P.gsaps[{gi}].ubs.map(u => u.cnes)"))
    pg.locator("#pis-vol button.lk", has_text=gnome).first.click(); pg.wait_for_timeout(300)
    conf("clicar na GSAP desce e atualiza a barra", gnome in pg.inner_text("#nav-cam") and num(cartao(pg, "ativ")) == sum(r["n"] for r in J if r["cnes"] in g_cnes), cartao(pg, "ativ"))
    unome = pg.evaluate(f"P.gsaps[{gi}].ubs[{ui}].nome")
    pg.locator(f'#pis-vol button.lk[data-c="{gnome} › {unome}"]').click(); pg.wait_for_timeout(300)
    da_ubs = [r for r in J if r["cnes"] == cnes]; ines = {i for i, e in EQS.items() if e["cnes"] == cnes}
    conf("UBS: atividades = dados", num(cartao(pg, "ativ")) == sum(r["n"] for r in da_ubs), cartao(pg, "ativ"))
    conf("UBS: % de equipes com registro", cartao(pg, "eq") == pct(com_reg(ines, ULT), len(ines)), pg.inner_text("#pis-c-eq").replace("\n", " "))
    grade = pg.eval_on_selector_all("#pis-ind tbody tr[data-ine]", "l => l.map(r => [r.dataset.ine, [...r.querySelectorAll('td.m')].map(c => +c.dataset.v)])")
    esperado = {i: [sum(r["n"] for r in bruto if r["ine"] == i and r["compt"] == m and r["proc"] in SETE) for m in M12] for i in ines}
    conf("UBS: mês a mês por equipe = dados", dict((i, v) for i, v in grade) == esperado, f"{len(grade)} equipes")
    sem_lin = [l for l in linhas(pg, "#pis-vol tbody tr") if l[0] == "Sem equipe vinculada"]
    conf("UBS: linha 'Sem equipe vinculada' = dados", bool(sem_lin) and num(sem_lin[0][1]) == sum(r["n"] for r in da_ubs if not r["ine"]))
    conf("o link guarda a aba e a unidade", all(x in pg.evaluate("location.hash") for x in ("v=pis", "g=", "u=" + cnes)))
    pg2 = nova(nav, hash_=pg.evaluate("location.hash")); pg2.wait_for_selector("#pis-vol table")
    conf("abrir o link volta à aba PIS na mesma UBS", pg2.locator("#vista-pis").is_visible() and num(cartao(pg2, "ativ")) == sum(r["n"] for r in da_ubs)); pg2.close()
    ine = max(esperado, key=lambda i: sum(esperado[i]))
    pg.locator(f'#pis-ind tr[data-ine="{ine}"] button.lk').click(); pg.wait_for_timeout(300)
    conf("equipe: atividades = dados", num(cartao(pg, "ativ")) == sum(r["n"] for r in da_ubs if r["ine"] == ine), cartao(pg, "ativ"))
    conf("equipe: linha destacada no volume e grade só dela", pg.locator("#pis-vol tr.sel-linha").count() == 1 and pg.locator("#pis-ind tbody tr[data-ine]").count() == 1)
    pg.click("#aba-h"); pg.wait_for_timeout(300)
    conf("a unidade escolhida vale nas outras abas", pg.locator(f"#g{gi}u{ui}").get_attribute("open") is not None)
    pg.click('#nav-cam [data-n="r"]'); pg.click("#aba-pis"); pg.wait_for_timeout(300)

    # ---- sem senha: nada nominal na tela
    corpo = norm(pg.evaluate("document.body.textContent"))
    conf("sem senha: nenhum nome na página e quadro fechado", not any(n in corpo for n in nomes) and pg.locator("#pis-quem .restrito-nota").count() == 1 and pg.locator("#pis-quem table").count() == 0)

    # ---- com senha
    pg.click("#pis-quem button.lk-entrar"); pg.wait_for_selector("#dlg-senha[open]"); pg.click("#senha-cancelar"); entrar(pg)
    pg.wait_for_selector("#pis-quem table")
    q = linhas(pg, "#pis-quem tbody tr")
    conf("quem conduz: uma linha por profissional e unidade", len(q) == len({(r["cns"], r["cnes"]) for r in J}), len(q))
    conf("quem conduz: soma das atividades e das sem equipe", sum(num(l[4]) for l in q) == sum(r["n"] for r in J) and sum(num(l[6]) for l in q) == sum(r["n"] for r in J if not r["ine"]))
    # equipe provável, recalculada aqui: equipes do profissional na mesma unidade do registro
    lot = defaultdict(set)
    for chave, l in ref["lotacao"].items():
        for x in l: lot[x["cns"]].add((chave[4:] if chave.startswith("UBS:") else ref["equipes"].get(chave, {}).get("cnes"), "" if chave.startswith("UBS:") else chave))
    prov = amb = 0
    for cns, c in {(r["cns"], r["cnes"]) for r in J if not r["ine"]}:
        es = [i for cc, i in lot.get(cns, ()) if cc == c and i]
        esf_ = [i for i in es if ref["equipes"][i]["tipo"] == "eSF"]
        if len(es) == 1 or (len(es) > 1 and len(esf_) == 1): prov += 1
        elif len(es) > 1: amb += 1
    conf("equipe provável só com equipe única (ou uma só eSF) na unidade; senão ambígua", sum("(provável)" in l[7] for l in q) == prov and sum(l[7] == "ambígua" for l in q) == amb, f"{prov} prováveis, {amb} ambíguas")
    conf("quem não tem registro sem equipe não ganha equipe provável", all(l[7] == "–" and l[8] == "–" for l in q if num(l[6]) == 0))
    conf("os números abertos não mudam ao entrar", num(cartao(pg, "ativ")) == sum(r["n"] for r in reg))
    pg.click("#btn-entrar"); pg.wait_for_selector("#arvore details.g", state="attached"); pg.wait_for_timeout(500)
    conf("Sair: os nomes saem da página", not pg.evaluate("document.body.classList.contains('aberto')") and not any(n in norm(pg.evaluate("document.body.textContent")) for n in nomes))

    # ---- celular e modo escuro
    m = nova(nav, 390, 800); m.click("#aba-pis"); m.wait_for_selector("#pis-vol table")
    conf("celular: sem rolagem lateral (Região)", sem_rolagem(m))
    m.click("#pis-ind details summary"); conf("celular: sem rolagem lateral com as equipes abertas", sem_rolagem(m))
    entrar(m); m.wait_for_selector("#pis-quem table"); conf("celular: sem rolagem lateral com os nomes", sem_rolagem(m))
    m.click("#btn-entrar"); m.close()
    d = nova(nav, color_scheme="dark"); d.click("#aba-pis"); d.wait_for_selector("#pis-vol table")
    conf("modo escuro: cartões com o fundo escuro", d.evaluate("getComputedStyle(document.querySelector('#pis-cartoes div')).backgroundColor") == "rgb(27, 33, 41)")
    d.screenshot(path=str(RAIZ / "testes" / "shot_pis_escuro.png")); d.close()
    nav.close()

print("erros de console:", erros or "nenhum")
if falhas or erros:
    print("FALHAS:", falhas); sys.exit(1)
print("RESULTADO: tudo certo")
