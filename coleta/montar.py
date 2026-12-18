"""Agrega os dados brutos na hierarquia GSAP -> UBS -> equipe -> profissionais e calcula alertas.
Entradas: coleta/referencia.json (lotação do RH, com o CNS já embaralhado), dados/brutos/*.json (coleta.py, razao.py,
regioes.py, usuarios.py e coleta_pis.py) e, opcional, coleta/ivt_apsdf_2024.json (IVT por equipe).
Saída:   site/painel.js e dados/painel.json: só agregados (Região, GSAP, UBS, equipe), SEM nenhum nome de servidor.
         site/nominal.js: tudo o que identifica servidor (lista de profissionais por equipe, alertas com nomes, inconsistências,
         força de trabalho, IVT), CIFRADO com a senha dos gestores (AES-GCM; chave derivada da senha por PBKDF2-SHA256).
         Sem senha configurada, o bloco nominal não é gerado.
         CNS, CPF e matrícula não existem em nenhuma saída: o CNS chega aqui já embaralhado (sigilo.hc) e só liga a
         lotação à produção; CPF e matrícula nem são lidos da planilha de RH.
Uso: python montar.py"""
import base64, gzip, hashlib, json, math, os, re, unicodedata
from collections import Counter, defaultdict
import datetime as dt
from comum import AQUI, RAIZ, OUT as BR, BRT, hoje_brt, PIS_AGL_7, PIS_OUTRAS
from familias import FAMILIAS, COD2FAM
from motivos import NOMES as MOT_NOMES, fam_cid, fam_ciap, SEM_CID
from sigilo import hc   # CNS -> código embaralhado

ref = json.load(open(AQUI / "referencia.json", encoding="utf-8"))
_m = re.search(r"(\d{2})[ .](\d{4})", ref.get("fonte", ""))   # competência da planilha de RH, tirada do nome do arquivo
RH_ROT = (["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"][int(_m.group(1)) - 1] + "/" + _m.group(2)) if _m and 1 <= int(_m.group(1)) <= 12 else "data não identificada"
log = json.load(open(BR / "_log.json", encoding="utf-8"))
MESES = log["meses"]; NM = len(MESES); IX = {m: i for i, m in enumerate(MESES)}
hoje = hoje_brt()
MES_PARCIAL = f"{hoje.year}-{hoje.month:02d}"          # mês em curso: incompleto, fora de alertas
ULT = MESES[-2] if MESES[-1] == MES_PARCIAL else MESES[-1]   # último mês completo
IU = IX[ULT]
_MA = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
def rot_mes(m): return f"{_MA[int(m[5:7]) - 1]}/{m[2:4]}" if m else "–"

IND = {  # id: (nome, unidade, nível: 'prof' = por profissional e equipe; 'eq' = só equipe)
    "atend": ("Atendimentos individuais", "atendimentos", "prof"),
    "atend_med": ("  de médicos", "atendimentos", "prof"),
    "atend_enf": ("  de enfermeiros", "atendimentos", "prof"),
    "visitas": ("Visitas domiciliares (ACS)", "visitas", "prof"),
    "visitas_ok": ("  visitas realizadas", "visitas", "prof"),
    "vacinas": ("Doses de vacina aplicadas", "doses", "prof"),
    "coletivas": ("Atividades coletivas", "atividades", "prof"),
    "participantes": ("  participantes", "pessoas", "prof"),
    "prenatal": ("Atendimentos de pré-natal", "atendimentos", "eq"),
    "has": ("Atendimentos de hipertensão", "atendimentos", "eq"),
    "dm": ("Atendimentos de diabetes", "atendimentos", "eq"),
    "mental": ("Atendimentos de saúde mental", "atendimentos", "eq"),
    "colo": ("Atendimentos por rastreio do colo do útero", "atendimentos", "eq"),
    "mama": ("Atendimentos por rastreio do câncer de mama", "atendimentos", "eq"),
    "ist": ("Atendimentos por IST", "atendimentos", "eq"),
    "odonto1": ("Primeira consulta odontológica", "consultas", "eq"),
    "odonto": ("Consultas odontológicas (total)", "consultas", "eq"),
}
GRP = {k: "Atendimento e produção" for k in IND}
for _k in ("prenatal", "has", "dm", "mental", "colo", "mama", "ist", "odonto1", "odonto"): GRP[_k] = "Condições avaliadas e odontologia (só por equipe)"
for _k, (_nome, _c) in FAMILIAS.items(): IND[_k] = (_nome, "procedimentos", "prof"); GRP[_k] = "Procedimentos"
for _k, _n in MOT_NOMES.items(): IND[_k] = (_n, "CID registrados", "eq"); GRP[_k] = "Motivos de consulta (CID, só por equipe)"
TIPOS_ACESSO = {"Consulta no dia": "a_dia", "Consulta agendada": "a_agend", "Consulta agendada programada / Cuidado continuado": "a_prog",
                "Atendimento de urgência": "a_urg", "Escuta inicial / Orientação": "a_escuta"}
for _k, _n in (("a_dia", "Consulta no dia (demanda espontânea)"), ("a_agend", "Consulta agendada"), ("a_prog", "Consulta agendada programada (cuidado continuado)"),
               ("a_urg", "Atendimento de urgência"), ("a_escuta", "Escuta inicial e orientação"), ("atend_out", "Atendimentos de outros profissionais")):
    IND[_k] = (_n, "atendimentos", "eq"); GRP[_k] = "Perfil de acesso (só por equipe)"
TIPO_POS = {t: j for j, t in enumerate(TIPOS_ACESSO)}   # dia, agendada, programada, urgência, escuta inicial
COND_MAP = {"prenatal": "Pré-natal", "has": "Hipertensão arterial", "dm": "Diabetes", "mental": "Saúde mental",
            "colo": "Rast. câncer do colo do útero", "mama": "Rast. câncer de mama", "ist": "D.Transmissíveis - DST"}

def L(n): return json.load(open(BR / f"{n}.json", encoding="utf-8"))
# ---- indicador 'consultas por mil hab.' (RIPSA COB.1.01): denominadores ----
_cad = L("cadastros") if (BR / "cadastros.json").exists() else []
CAD_COMP = max((c["comp"] for c in _cad), default=None)          # última competência de cadastros no InfoSaúde (a base está sem atualização)
CAD_CNES, CAD_INE, CAD_INE_CNES = defaultdict(int), defaultdict(int), defaultdict(set)
for _c in _cad:
    if _c["comp"] != CAD_COMP: continue
    CAD_CNES[str(_c["cnes"]).zfill(7)] += _c["n"] or 0
    if _c["ine"] and str(_c["ine"]).isdigit():
        CAD_INE[str(_c["ine"]).zfill(10)] += _c["n"] or 0; CAD_INE_CNES[str(_c["ine"]).zfill(10)].add(str(_c["cnes"]).zfill(7))
CENSO_2022 = {"Região Norte": 345286, "Distrito Federal": 2817381}   # DF: IBGE SIDRA 4709; Norte: soma das 4 RAs pelo IPEDF (malha preliminar, mar/2024). Sem valor para as outras regiões.
BRASIL_RIPSA = {"2022": 883, "2023": 1021, "2024": 1128}           # RIPSA 3ª ed. (jun/2026), ficha COB.1.01, consultas médicas na APS por mil hab.
def zeros(): return [0] * NM
def titulo(s):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    peq = {"de", "da", "do", "dos", "das", "e"}
    t = " ".join(w.lower() if w.lower() in peq and i else w.capitalize() for i, w in enumerate(s.split(" ")))
    SIGLAS = {"Ubs": "UBS", "Ii": "II", "Der": "DER", "Esf": "eSF", "Acs": "ACS", "Thd": "THD", "Sob": "SOB", "Cepis": "CEPIS"}
    t = " ".join(SIGLAS.get(w, w) for w in t.split(" "))   # palavra inteira, sem regex: nao troca o inicio de Sobradinho
    return t
_SEQ = {}
def pid(chave): return _SEQ.setdefault(chave, f"p{len(_SEQ) + 1}")   # id sequencial: nada derivado do CNS sai do gerador
def norm_nome(s): return re.sub(r"[^A-Z]", "", unicodedata.normalize("NFD", str(s or "")).upper())   # só letras A-Z, sem qualquer acento
def ine10(x):
    x = str(x or "")
    return x.zfill(10) if x.isdigit() else ""

# ---------- estrutura a partir do RH ----------
ubs_ref = ref["ubs"]; eq_ref = ref["equipes"]; lot_ref = ref["lotacao"]
APS = {c: u for c, u in ubs_ref.items() if re.match(r"UBS", u["nome_rh"] or "")}   # só UBS na hierarquia
estr = {}   # cnes -> {"gsap","nome","ra","eq": {ine: {...}}}
def no_ubs(cnes, nome=None):
    if cnes not in estr:
        u = ubs_ref.get(cnes, {})
        estr[cnes] = {"cnes": cnes, "nome": titulo(u.get("nome_rh") or nome or cnes), "sigla": nome, "ra": u.get("ra"), "gsap": u.get("gsap") or f"Fora do RH de {RH_ROT}", "eq": {}}
    return estr[cnes]
def no_eq(cnes, ine, tipo=None, nome=None, nome_prod=None):
    u = no_ubs(cnes, nome_prod)
    chave = ine or "SEM"
    if chave not in u["eq"]:
        e = eq_ref.get(ine, {}) if ine else {}
        if ine:
            nm = e.get("nome") or f"INE {ine} (fora do RH de {RH_ROT})"
        else:
            nm = "Sem equipe vinculada"
        u["eq"][chave] = {"ine": ine, "nome": nm, "tipo": e.get("tipo") or tipo or ("—" if not ine else "?"), "zona": e.get("zona"),
                          "prof": {}, "serie": {k: zeros() for k, v in IND.items()}, "no_rh": bool(e)}
    return u["eq"][chave]

for cnes in APS: no_ubs(cnes)
for ine, e in eq_ref.items():
    if e["cnes"] in APS: no_eq(e["cnes"], ine)

SEM_IDENTIFICACAO = {"producao": 0, "lotacao": 0}   # linhas sem CNS e sem nome: não há como saber quem é, então são puladas e contadas
def no_prof(eq, cns, nome, cat=None):
    chave = cns or norm_nome(nome)
    if chave not in eq["prof"]:
        eq["prof"][chave] = {"id": pid(chave), "nome": titulo(nome), "cat": cat, "cargo": None, "chs": None, "lotado": False, "serie": {}}
    p = eq["prof"][chave]
    if cat and not p["cat"]: p["cat"] = cat
    return p

# lotados (RH) -> aparecem mesmo sem produção
VINC = {}
for ine, lista in lot_ref.items():
    if ine.startswith("UBS:"): continue
    e = eq_ref.get(ine)
    if not e or e["cnes"] not in APS: continue
    eqn = no_eq(e["cnes"], ine)
    for x in lista:
        if not (x["cns"] or norm_nome(x["nome"])): SEM_IDENTIFICACAO["lotacao"] += 1; continue
        p = no_prof(eqn, x["cns"], x["nome"], x["cat"])
        p.update(lotado=True, cargo=x["cargo"], chs=x["chs"], cat=x["cat"] or p["cat"])
        VINC[p["id"]] = x.get("vinculo")        # só alimenta o quadro "Força de trabalho" (bloco cifrado); não fica no profissional

lot_ubs = {}   # chave do profissional -> CNES, para quem está no RH lotado na UBS sem equipe (senão viraria "não consta na lotação")
for _k, _lista in lot_ref.items():
    if _k.startswith("UBS:"):
        for _x in _lista:
            _chave = _x["cns"] or norm_nome(_x["nome"])
            if _chave: lot_ubs[_chave] = _k[4:]
            else: SEM_IDENTIFICACAO["lotacao"] += 1

def soma_serie(p, ind, i, v):
    s = p["serie"].setdefault(ind, zeros()); s[i] += v

fora_aps = defaultdict(lambda: zeros())  # produção da Região Norte em unidades fora da APS (hospitais etc.)

def processa(nome_arq, fn):
    for l in L(nome_arq):
        i = IX.get(l["compt"])
        if i is None: continue
        if l.get("cns"): l["cns"] = hc(l["cns"])
        cnes = str(l["cnes"]).zfill(7)
        if cnes not in APS:
            fn(None, None, l, i, cnes); continue
        if "nome" in l and not (l.get("cns") or norm_nome(l["nome"])):    # linha de profissional sem CNS e sem nome
            SEM_IDENTIFICACAO["producao"] += 1; continue
        ine = ine10(l["ine"])
        eq = no_eq(cnes, ine, tipo=l.get("tipo_eq"), nome_prod=l.get("ubs"))
        fn(eq, None, l, i, cnes)

def f_atend(eq, _, l, i, cnes):
    n = l["n"] or 0
    if eq is None: fora_aps[nome_unid(cnes, l)][i] += n; return
    p = no_prof(eq, l["cns"], l["nome"], titulo(l["cat"]))
    for ind in ["atend"] + (["atend_med"] if l["cat"] == "MÉDICO" else []) + (["atend_enf"] if l["cat"] == "ENFERMEIRO" else []):
        soma_serie(p, ind, i, n); eq["serie"][ind][i] += n
    if TIPOS_ACESSO.get(l["tipo"]): eq["serie"][TIPOS_ACESSO[l["tipo"]]][i] += n          # perfil de acesso: só no nível da equipe
    if l["cat"] in ("MÉDICO", "ENFERMEIRO") and TIPO_POS.get(l["tipo"]) is not None and IU - 11 <= i <= IU:   # por profissional (só bloco nominal): total de 12 meses por tipo, na ordem de TIPOS_ACESSO
        p.setdefault("tp", [0] * 5)[TIPO_POS[l["tipo"]]] += n
    if l["cat"] not in ("MÉDICO", "ENFERMEIRO"): eq["serie"]["atend_out"][i] += n
def nome_unid(cnes, l): return l.get("ubs") or cnes
def f_vis(eq, _, l, i, cnes):
    if eq is None: return
    n = l["n"] or 0; p = no_prof(eq, l["cns"], l["nome"], titulo(re.sub(r"^ACS - ", "", l["cat"] or "")))
    soma_serie(p, "visitas", i, n); eq["serie"]["visitas"][i] += n
    if l["desfecho"] == "Visita realizada": soma_serie(p, "visitas_ok", i, n); eq["serie"]["visitas_ok"][i] += n
def f_vac(eq, _, l, i, cnes):
    if eq is None: return
    n = l["n"] or 0; p = no_prof(eq, l["cns"], l["nome"], titulo(l["cat"]))
    soma_serie(p, "vacinas", i, n); eq["serie"]["vacinas"][i] += n
def f_col(eq, _, l, i, cnes):
    if eq is None: return
    n = l["n"] or 0; q = l["participantes"] or 0; p = no_prof(eq, l["cns"], l["nome"], titulo(l["cat"]))
    soma_serie(p, "coletivas", i, n); soma_serie(p, "participantes", i, q); eq["serie"]["coletivas"][i] += n; eq["serie"]["participantes"][i] += q
def f_cond(eq, _, l, i, cnes):
    if eq is None: return
    for ind, c in COND_MAP.items(): eq["serie"][ind][i] += l.get(c) or 0
def f_odo(eq, _, l, i, cnes):
    if eq is None: return
    eq["serie"]["odonto1"][i] += l.get("primeira") or 0; eq["serie"]["odonto"][i] += l.get("n") or 0

def f_mot(eq, _, l, i, cnes):
    if eq is None: return
    fam = fam_cid(l["cid"])
    if fam == SEM_CID[0] and TEM_CIAP: return     # sem CID: o motivo vem do CIAP (motivos_ciap), para não contar duas vezes
    eq["serie"][fam][i] += l["n"] or 0

TEM_CIAP = (BR / "motivos_ciap.json").exists()   # registros sem CID, por CIAP (coleta.py); sem o arquivo, sem CID = sem motivo
def f_motc(eq, _, l, i, cnes):
    if eq is None: return
    eq["serie"][fam_ciap(l["ciap"])][i] += l["n"] or 0

def f_proc(eq, _, l, i, cnes):
    fam = COD2FAM.get(str(l["cod"]))
    if eq is None or not fam: return
    n = l["n"] or 0; p = no_prof(eq, l["cns"], l["nome"], titulo(l["cat"]))
    soma_serie(p, fam, i, n); eq["serie"][fam][i] += n

for arq, fn in (("motivos", f_mot),) + ((("motivos_ciap", f_motc),) if TEM_CIAP else ()) + (("procedimentos", f_proc), ("atendimentos", f_atend), ("visitas", f_vis), ("vacinas", f_vac), ("coletivas", f_col), ("condicoes", f_cond), ("odonto", f_odo)):
    processa(arq, fn)

# ---------- séries agregadas, estatísticas e alertas ----------
def soma_listas(listas):
    out = zeros()
    for s in listas:
        for i, v in enumerate(s): out[i] += v
    return out
def agrega(series_dicts):
    return {k: soma_listas([d[k] for d in series_dicts if k in d]) for k in IND if any(k in d for d in series_dicts)}
def media(s, a, b): return sum(s[a:b]) / max(b - a, 1)
def med12(s):   # "habitual" = mediana dos 12 meses anteriores ao último mês completo (o mês avaliado não entra); mesma regra da página
    v = sorted(s[max(IU - 12, 0):IU]); n = len(v)
    return (v[(n - 1) // 2] + v[n // 2]) / 2 if n else 0
def var_ano(s):
    base = s[IU - 12] if IU >= 12 else None
    return None if not base else round(s[IU] / base - 1, 3)

alertas = []
alertas_nominais = []   # mesma chave (caminho, tipo), texto com nomes: vai só para o bloco cifrado
def alerta(nivel, tipo, path, texto, valor=None, nominal=None):
    alertas.append({"nivel": nivel, "tipo": tipo, "caminho": path, "texto": texto, "valor": round(valor, 4) if isinstance(valor, float) else valor})
    if nominal: alertas_nominais.append({"caminho": path, "tipo": tipo, "texto": nominal})

ALERTA_QUEDA = 0.30; BASE_MIN_EQ = 150; BASE_MIN_UBS = 600
# eSF que mudou de UBS: a mesma INE para de registrar numa UBS e segue ativa em outra (não é equipe parada)
migrou = {}
_por_ine = defaultdict(list)
for _cnes, _u in estr.items():
    for _e in _u["eq"].values():
        if _e["ine"] and _e["tipo"] == "eSF" and _e["serie"].get("atend"):
            _s = _e["serie"]["atend"]; _por_ine[_e["ine"]].append((_cnes, _u["nome"], max((i for i, x in enumerate(_s) if x), default=-1)))
for _ine, _v in _por_ine.items():
    if len(_v) < 2: continue
    _vivo = max(_v, key=lambda t: t[2])
    for _cnes, _nome, _ult in _v:
        if _cnes != _vivo[0] and _ult < IU and _vivo[2] >= IU:
            migrou[(_cnes, _ine)] = {"para": _vivo[1], "ultimo": MESES[_ult] if _ult >= 0 else None}

# duas equipes com o mesmo nome na mesma UBS: o caminho "GSAP › UBS › equipe" identifica a equipe na página e nos alertas, então precisa ser único
for _u in estr.values():
    _nm = defaultdict(list)
    for _e in _u["eq"].values(): _nm[_e["nome"]].append(_e)
    for _l in _nm.values():
        if len(_l) > 1:
            for _e in _l: _e["nome"] += f" (INE {_e['ine']})"

gsaps = defaultdict(lambda: {"ubs": []})
for cnes, u in estr.items():
    equipes = []
    for chave, e in u["eq"].items():
        profs = []
        for p in e["prof"].values():
            p["serie"] = {k: v for k, v in p["serie"].items() if any(v)}
            recente = sum(sum(v[max(IU - 2, 0):IU + 1]) for v in p["serie"].values())
            p["ativo"] = bool(p["lotado"] or recente)
            p["ultimo"] = next((MESES[j] for j in range(NM - 1, -1, -1) if any(v[j] for v in p["serie"].values())), None)
            profs.append(p)
        profs.sort(key=lambda p: (not p["ativo"], not p["lotado"], -(sum(p["serie"].get("atend", [0])) + sum(p["serie"].get("visitas", [0]))), p["nome"]))
        e["prof"] = profs
        e["serie"] = {k: v for k, v in e["serie"].items() if any(v)}
        e["kpi"] = {}
        caminho = f"{u['gsap']} › {u['nome']} › {e['nome']}"
        s = e["serie"].get("atend", zeros())
        mig = migrou.get((cnes, e["ine"])) if e["ine"] else None
        if mig:
            e["migrou"] = mig
            alerta("media", "equipe mudou de UBS", caminho, f"Esta equipe (INE {e['ine']}) passou a registrar na {mig['para']}; o último registro aqui foi em {rot_mes(mig['ultimo'])}. Não é equipe parada: confira se a lotação no RH está atualizada.", 0)
        elif e["tipo"] == "eSF":
            hist = med12(s)
            if s[IU] == 0 and hist >= 100:
                alerta("alta", "equipe zerada", caminho, f"Nenhum atendimento individual em {rot_mes(ULT)} (habitual, mediana dos 12 meses anteriores: {hist:.0f}).", 0)
            elif var_ano(s) is not None and var_ano(s) <= -ALERTA_QUEDA and s[IU - 12] >= BASE_MIN_EQ:
                alerta("media", "queda de atendimentos", caminho, f"Atendimentos {var_ano(s):+.0%} contra {rot_mes(MESES[IU-12])} ({s[IU-12]} → {s[IU]}).", var_ano(s))
            med = e["serie"].get("atend_med", zeros())
            if med[IU] == 0 and med12(med) >= 30:
                alerta("alta", "sem atendimento médico", caminho, f"Nenhum atendimento de médico em {rot_mes(ULT)} (habitual, mediana dos 12 meses anteriores: {med12(med):.0f}/mês).", 0)
            lot_acs = [p for p in profs if p["lotado"] and (p["cat"] or "").startswith("Agente")]
            sem_vis = [p["nome"] for p in lot_acs if not p["serie"].get("visitas", zeros())[IU]]
            if sem_vis:
                _pub = f"{len(sem_vis)} de {len(lot_acs)} ACS lotados sem visita registrada em {rot_mes(ULT)}"
                alerta("media", "ACS sem visita", caminho, _pub, len(sem_vis), nominal=_pub + ": " + ", ".join(sem_vis[:4]) + ("…" if len(sem_vis) > 4 else ""))
            n3 = sum(s[max(IU - 2, 0):IU + 1])
            for fam, rot in (("p_cito", "coleta de citopatológico"), ("p_ts_sif", "teste rápido de sífilis")):
                if n3 >= 300 and not sum(e["serie"].get(fam, zeros())[max(IU - 2, 0):IU + 1]):
                    alerta("media", "sem registro de procedimento", caminho, f"Nenhum registro de {rot} em {rot_mes(MESES[max(IU-2,0)])} a {rot_mes(ULT)} (a equipe teve {n3} atendimentos no período).", 0)
        e["kpi"] = {"atend_ult": s[IU], "var_ano": var_ano(s)}
        if e["ine"] and CAD_INE.get(e["ine"]) and not mig:
            _onde = CAD_INE_CNES.get(e["ine"], set())
            if cnes in _onde or not _onde or all((c, e["ine"]) in migrou for c in _onde): e["cad"] = CAD_INE[e["ine"]]
        equipes.append(e)
    ordem = {"eSF": 0, "eSB": 1, "eMulti": 2, "eCR": 3}
    equipes.sort(key=lambda e: (e["ine"] == "", ordem.get(e["tipo"], 9), e["nome"]))
    ser = agrega([e["serie"] for e in equipes])
    if (var_ano(ser.get("atend", zeros())) or 0) <= -ALERTA_QUEDA and ser.get("atend", zeros())[IU - 12 if IU >= 12 else 0] >= BASE_MIN_UBS:
        a = ser["atend"]; alerta("media", "queda de atendimentos", f"{u['gsap']} › {u['nome']}", f"UBS: atendimentos {var_ano(a):+.0%} contra {rot_mes(MESES[IU-12])} ({a[IU-12]} → {a[IU]}).", var_ano(a))
    sem = sum(e["serie"].get("atend", zeros())[IU] for e in equipes if not e["ine"])
    tot = (ser.get("atend") or zeros())[IU]
    if tot >= 200 and sem / tot >= 0.30:
        alerta("media", "produção sem equipe", f"{u['gsap']} › {u['nome']}", f"{sem/tot:.0%} dos atendimentos de {rot_mes(ULT)} ({sem} de {tot}) sem equipe vinculada.", sem / tot)
    gsaps[u["gsap"]]["ubs"].append({"cnes": cnes, "nome": u["nome"], "sigla": u["sigla"], "ra": u["ra"], "equipes": equipes, "serie": ser, "cad": CAD_CNES.get(cnes) or None,
                                    "n_esf": sum(1 for e in equipes if e["tipo"] == "eSF")})

saida_g = []
for g, d in sorted(gsaps.items(), key=lambda t: (t[0].startswith("Fora"), t[0])):
    d["ubs"].sort(key=lambda x: x["nome"])
    saida_g.append({"nome": g, "ubs": d["ubs"], "serie": agrega([x["serie"] for x in d["ubs"]]), "n_esf": sum(x["n_esf"] for x in d["ubs"])})
regiao = agrega([g["serie"] for g in saida_g])

# ---------- tipo de UBS e de equipe ----------
# Porte (parte aberta): terços da população cadastrada da UBS, na última competência do InfoSaúde (a base está sem atualização).
# Zona (parte aberta): campo "Urbana/Rural" de cada equipe na planilha de RH; a UBS leva a contagem das suas equipes (nada é estimado).
# IVT (SÓ bloco cifrado): IVT-APSDF 2024 (Nota Técnica 5/2024 SES/SAIS/COAPS), por INE da eSF; sem INE na lista = "sem IVT", não se estima.
_ubs_l = [u for g in saida_g for u in g["ubs"]]
_cads = sorted(u["cad"] for u in _ubs_l if u["cad"])
def _corte(q): return _cads[max(math.ceil(len(_cads) * q) - 1, 0)] if _cads else None
C1, C2 = _corte(1 / 3), _corte(2 / 3)
PORTE_ROT = f"Porte pela população cadastrada em {rot_mes(CAD_COMP)} (base parada nessa data): pequeno até {C1:,} · médio de {C1 + 1:,} a {C2:,} · grande acima de {C2:,}".replace(",", ".") if _cads else None
for u in _ubs_l:
    u["porte"] = None if not u["cad"] or not _cads else ("Pequeno" if u["cad"] <= C1 else "Médio" if u["cad"] <= C2 else "Grande")
    _zn = defaultdict(int)
    for e in u["equipes"]:
        if e["ine"] and e.get("zona") in ("Urbana", "Rural") and e["tipo"] == "eSF": _zn[e["zona"]] += 1
    u["zona_n"] = dict(_zn) or None
    u["zona"] = None if not _zn else (next(iter(_zn)) if len(_zn) == 1 else "Mista")
IVT_ARQ = AQUI / "ivt_apsdf_2024.json"
IVT = {x["ine"]: (x["ivt"], x["classe"]) for x in json.load(open(IVT_ARQ, encoding="utf-8"))} if IVT_ARQ.exists() else {}
FAIXAS = ["Baixa", "Média", "Alta"]
IVT_SEM = "sem IVT (equipe criada depois de 2024)"
ivt_eq, ivt_ubs, _ivt_usados = {}, {}, set()
for u in (_ubs_l if IVT else ()):     # sem o arquivo do IVT não há o que casar
    cont, sem = {f: 0 for f in FAIXAS}, 0
    for e in u["equipes"]:
        if e["tipo"] != "eSF" or not e["ine"] or e.get("migrou"): continue
        if e["ine"] in IVT:
            ivt_eq[f"{u['cnes']}|{e['ine']}"] = list(IVT[e["ine"]]); cont[IVT[e["ine"]][1]] += 1; _ivt_usados.add(e["ine"])
        else: sem += 1
    mx = max(cont.values()); top = [f for f in FAIXAS if cont[f] == mx] if mx else []
    ivt_ubs[u["cnes"]] = {"c": cont, "sem": sem, "faixa": top[0] if len(top) == 1 else None, "empate": top if len(top) > 1 else None}
IVT_FORA = sorted(set(IVT) - _ivt_usados)     # INE com IVT que não casou com eSF da Norte na lotação atual (só para o relatório de conferência)
alertas.sort(key=lambda a: (a["nivel"] != "alta", a["tipo"], a["caminho"]))

# ---------- Norte × DF × regiões: totais mensais por região de saúde (regioes.py) e população por ano ----------
def bloco_regioes():
    if not (BR / "regioes.json").exists() or not (BR / "populacao.json").exists(): return None
    POP = defaultdict(lambda: defaultdict(int))
    for x in L("populacao"):
        if x["reg"] and x["reg"].startswith("Região "): POP[x["reg"]][int(x["ano"])] += x["pop"] or 0
    S = defaultdict(lambda: defaultdict(lambda: [0] * NM)); tem = defaultdict(set)
    for x in L("regioes"):
        if x["reg"] in POP and x["compt"] in IX and x["ind"] in IND:
            S[x["reg"]][x["ind"]][IX[x["compt"]]] += x["n"] or 0; tem[x["ind"]].add(x["reg"])
    regs = sorted(POP, key=lambda r: (r != "Região Norte", r))
    return {"regs": regs, "pop": {r: {str(a): v for a, v in sorted(POP[r].items())} for r in regs},
            "inds": sorted(tem), "serie": {r: {k: v for k, v in S[r].items()} for r in regs},
            "nota": "DF = soma das 7 regiões de saúde (exclui serviços centralizados, contratados e privados). População: InfoSaúde por RA; ano sem população usa o último disponível."}
REGIOES = bloco_regioes()

# ---------- consultas por mil habitantes nas regiões de saúde (InfoSaúde ÷ população do InfoSaúde por RA) ----------
def bloco_razao():
    if not (BR / "razao_regioes.json").exists() or not (BR / "populacao.json").exists(): return None
    rz, pp = L("razao_regioes"), L("populacao")
    POPR = defaultdict(int)
    for x in pp:
        if x["reg"]: POPR[(int(x["ano"]), x["reg"])] += x["pop"] or 0
    POP_ANOS = defaultdict(dict)    # região -> {ano: população}, só anos com população
    for (a, r), v in POPR.items():
        if v: POP_ANOS[r][a] = v
    REGS = sorted({r for (_, r) in POPR if r.startswith("Região ")}, key=lambda r: (r != "Região Norte", r))
    N = defaultdict(int)
    for x in rz:
        if x["reg"] in REGS: N[(x["reg"], x["ano"], x["mes"], x["cat"])] += x["n"]
    uy, um = map(int, ULT.split("-"))
    def janela(ano_fim, mes_fim):      # 12 meses terminando em (ano_fim, mes_fim)
        return [((ano_fim * 12 + mes_fim - 1 - k) // 12, (ano_fim * 12 + mes_fim - 1 - k) % 12 + 1) for k in range(11, -1, -1)]
    def soma(regs, meses, cat): return sum(N[(r, a, m, cat)] for r in regs for a, m in meses)
    def pop_regiao(r, ano):     # ano sem população usa o maior ano anterior disponível (como diz a nota pública)
        anos = [a for a in POP_ANOS.get(r, ()) if a <= ano]
        return POP_ANOS[r][max(anos)] if anos else 0
    def popu(regs, ano): return sum(pop_regiao(r, ano) for r in regs)
    entes = [("Região Norte", ["Região Norte"]), ("Distrito Federal", REGS)] + [(r, [r]) for r in REGS if r != "Região Norte"]
    anos_ok = [a for a in range(2022, uy + (1 if um == 12 else 0)) if any(POP_ANOS.get(r, {}).get(a) for r in REGS)]   # só anos com população própria
    out = []
    for nome, regs in entes:
        anos = {}
        for a in anos_ok:
            meses = [(a, m) for m in range(1, 13)]
            anos[str(a)] = {"med": soma(regs, meses, "MÉDICO"), "enf": soma(regs, meses, "ENFERMEIRO"), "pop": popu(regs, a)}
        j1, j0 = janela(uy, um), janela(uy - 1, um)
        out.append({"nome": nome, "anos": anos,
                    "m12": {"med": soma(regs, j1, "MÉDICO"), "enf": soma(regs, j1, "ENFERMEIRO"), "pop": popu(regs, uy)},
                    "m12ant": {"med": soma(regs, j0, "MÉDICO"), "enf": soma(regs, j0, "ENFERMEIRO"), "pop": popu(regs, uy - 1)}})
    # bases alternativas de população (filtro da aba): Censo 2022 (só Norte e DF) e população cadastrada na última competência
    cr = L("cadastros_regiao") if (BR / "cadastros_regiao.json").exists() else []
    cad_reg = defaultdict(int)
    for x in cr:
        if x["comp"] == CAD_COMP and x["reg"] in REGS: cad_reg[x["reg"]] += x["n"] or 0
    for e in out:
        regs = REGS if e["nome"] == "Distrito Federal" else [e["nome"]]
        e["pop_censo"] = CENSO_2022.get(e["nome"])
        e["pop_cad"] = sum(cad_reg[r] for r in regs) or None
    return {"entes": out, "brasil": BRASIL_RIPSA, "anos": [str(a) for a in anos_ok], "cad_comp": CAD_COMP,
            "janela": f"{MESES[IU-11] if IU >= 11 else ''}", "ult": ULT,
            "cad_regiao": sum(CAD_CNES[c] for c in APS), "cad_df": sum(CAD_CNES.values())}
RAZAO = bloco_razao()
USUARIOS = L("usuarios") if (BR / "usuarios.json").exists() else None   # pessoas distintas e hiperfrequentadores (coleta/usuarios.py); só contagens por faixa

# ---------- separa o que identifica servidor (bloco nominal) do que é público ----------
SAL_SENHA = "6d1a1def6f094a28d4e7c3edea6257aa"     # sal fixo do PBKDF2 (não é segredo; fixo para o "lembrar neste navegador" valer entre atualizações)
ITERACOES = 600_000
SENHA_MIN = 12
EM_CI = bool(os.environ.get("GITHUB_ACTIONS"))
def _senha():
    s = os.environ.get("APS_SENHA")
    if not s:
        f = AQUI / "senha.local"
        if f.exists(): s = f.read_text(encoding="utf-8-sig")
    s = (s or "").strip()
    if s and len(s) < SENHA_MIN: raise SystemExit(f"A senha dos gestores precisa ter pelo menos {SENHA_MIN} caracteres: o arquivo cifrado é público e senha curta pode ser descoberta por tentativa.")
    return s
SENHA = _senha()
if EM_CI and not SENHA: raise SystemExit("APS_SENHA ausente ou vazia no GitHub: abortado para não publicar o painel sem a área dos gestores.")

# ---------- inconsistências de registro e de lotação (só na área dos gestores: vai inteiro para o bloco cifrado) ----------
incons = []
M3 = rot_mes(MESES[max(IU - 2, 0)]); ULT_R = rot_mes(ULT)
def s3(v): return sum(v[max(IU - 2, 0):IU + 1])
BASE_REG = ("atend", "visitas", "vacinas", "coletivas", "odonto") + tuple(FAMILIAS)   # séries disjuntas: cada registro conta uma vez
def p3(p): return sum(s3(v) for k, v in p["serie"].items() if k in BASE_REG)
_ID_UBS = {}
def lot_na_ubs(p): return _ID_UBS.get(p["id"])
def a3(p): return s3(p["serie"].get("atend", zeros()))
def inc(tipo, g, u, e, det, n=0, nome="", cat=""):
    incons.append({"tipo": tipo, "gsap": g["nome"], "ubs": u["nome"], "equipe": e["nome"] if e else "", "nome": nome, "cat": cat or "", "det": det, "n": n})
_pess = defaultdict(list)
# Saúde bucal: o InfoSaúde só traz a odontologia por equipe, não por profissional; dentista ou técnico sem registro individual não é inconsistência.
def so_por_equipe(cat): c = (cat or "").lower(); return any(t in c for t in ("dentista", "higiene dental", "saúde bucal", "saude bucal", "thd", "tsb", "asb"))
# Mesma equipe (INE) em mais de uma UBS (eMulti, eSB): só é 'sem produção' se não registrou em nenhuma delas.
_TOT_INE = defaultdict(int)
for g in saida_g:
    for u in g["ubs"]:
        for e in u["equipes"]:
            if e["ine"]: _TOT_INE[e["ine"]] += sum(sum(v[max(IU - 2, 0):IU + 1]) for k, v in e["serie"].items() if k in BASE_REG)
_ID_UBS.update({_SEQ[k]: c for k, c in lot_ubs.items() if k in _SEQ})
for g in saida_g:
    for u in g["ubs"]:
        for e in u["equipes"]:
            for p in e["prof"]: _pess[p["id"]].append((g, u, e, p))
for g in saida_g:
    for u in g["ubs"]:
        sem_ubs = sum(e["serie"].get("atend", zeros())[IU] for e in u["equipes"] if not e["ine"])
        for e in u["equipes"]:
            tot3 = sum(s3(v) for k, v in e["serie"].items() if k in BASE_REG)
            if not e["ine"]:      # produção registrada sem INE: quem registrou
                for p in e["prof"]:
                    if not p3(p): continue
                    lot = [(x[2], x[1]) for x in _pess[p["id"]] if x[3]["lotado"]]
                    _lu = lot_na_ubs(p)
                    onde = (f"lotado na {lot[0][0]['nome']} ({lot[0][1]['nome']})" if lot else
                            f"lotado na UBS, sem equipe, no RH de {RH_ROT} ({titulo(ubs_ref.get(_lu, {}).get('nome_rh') or _lu)})" if _lu else f"não consta na lotação de {RH_ROT}")
                    inc("sem_ine", g, u, e, f"{a3(p)} atendimentos e {p3(p) - a3(p)} outros registros sem equipe de {M3} a {ULT_R}; {onde}.", p3(p), p["nome"], p["cat"])
                continue
            s = e["serie"].get("atend", zeros())
            if e.get("migrou"):
                inc("mudou_ubs", g, u, e, f"INE {e['ine']} passou a registrar na {e['migrou']['para']}; último registro aqui em {rot_mes(e['migrou']['ultimo'])}. Conferir a lotação no RH.")
            elif not e["no_rh"] and tot3:
                inc("ine_fora_rh", g, u, e, f"INE {e['ine']} ({e['tipo']}) tem {tot3} registros de {M3} a {ULT_R}, mas não consta na planilha de RH de {RH_ROT}.", tot3)
            elif e["no_rh"] and not tot3 and not _TOT_INE[e["ine"]]:
                inc("eq_sem_prod", g, u, e, f"Equipe da planilha de RH de {RH_ROT} (INE {e['ine']}, {e['tipo']}) sem nenhum registro de {M3} a {ULT_R}.")
            if e["tipo"] == "eSF" and not e.get("migrou") and med12(s) >= 100 and s[IU] < 0.5 * med12(s) and sem_ubs >= 50:
                inc("lugar_errado", g, u, e, f"{s[IU]} atendimentos em {ULT_R} (habitual {med12(s):.0f}) e a UBS tem {sem_ubs} atendimentos sem equipe vinculada no mesmo mês: parte pode ser desta equipe.", sem_ubs)
            for p in e["prof"]:
                vinc = _pess[p["id"]]
                if p["lotado"]:
                    aqui = p3(p); fora = [(x, p3(x[3])) for x in vinc if x[3] is not p and p3(x[3])]
                    tfora = sum(n for _, n in fora)
                    if not aqui and not tfora and not so_por_equipe(p["cat"]):
                        inc("lot_sem_prod", g, u, e, f"Consta na lotação de {RH_ROT} e não tem nenhum registro de {M3} a {ULT_R} (pode ser férias, afastamento ou função sem registro).", 0, p["nome"], p["cat"])
                    elif tfora > aqui and tfora >= 20:
                        (xg, xu, xe, _), n = max(fora, key=lambda t: t[1])
                        inc("lot_outra", g, u, e, f"Lotado nesta equipe, com {aqui} registros aqui e {tfora} em outro lugar de {M3} a {ULT_R}; o maior volume está em {xe['nome']} ({xu['nome']}).", tfora, p["nome"], p["cat"])
                elif p3(p) >= 10 and not any(x[3]["lotado"] for x in vinc) and not lot_na_ubs(p):
                    inc("prod_fora_rh", g, u, e, f"{p3(p)} registros nesta equipe de {M3} a {ULT_R} e não consta na lotação de {RH_ROT}.", p3(p), p["nome"], p["cat"])
for a in alertas:
    if a["tipo"] == "sem registro de procedimento":
        gn, un, en = a["caminho"].split(" › ")
        incons.append({"tipo": "lugar_errado", "gsap": gn, "ubs": un, "equipe": en, "nome": "", "cat": "", "det": a["texto"] + " Pode estar sendo registrado em outra equipe, sem equipe ou fora do campo de procedimento.", "n": 0})
incons.sort(key=lambda x: (x["tipo"], x["gsap"], x["ubs"], x["equipe"], -x["n"], x["nome"]))

# ---------- força de trabalho (só no bloco cifrado): lotados por categoria, produção em 12 meses, vínculo e carga horária ----------
def cat_grupo(c):
    c = (c or "").lower()
    if "médic" in c or "medic" in c: return "Médico"
    if "enfermeiro" in c: return "Enfermeiro"
    if "técnico" in c and "enferm" in c or "tecnico" in c and "enferm" in c: return "Técnico de enfermagem"
    if "agente comunit" in c: return "ACS"
    if "cirurgi" in c or "dentista" in c: return "Cirurgião-dentista"
    if "higiene dental" in c or "thd" in c or "saúde bucal" in c or "saude bucal" in c or "asb" in c or "tsb" in c: return "THD/ASB"
    return "Outros"
CATS_FT = ["Médico", "Enfermeiro", "Técnico de enfermagem", "ACS", "Cirurgião-dentista", "THD/ASB", "Outros"]
def p12(p): return sum(sum(v[max(IU - 11, 0):IU + 1]) for k, v in p["serie"].items() if k in BASE_REG)
def prod12(pid_): return sum(p12(x[3]) for x in _pess.get(pid_, []))
def linha_ft(pessoas):    # pessoas: {id: (categoria, chs, vínculo)}; cada pessoa conta uma vez
    r = {"n": len(pessoas), "cat": {c: 0 for c in CATS_FT}, "res": 0, "com": 0, "sem": 0, "ch": 0, "e40": 0.0, "sch": 0, "vinc": defaultdict(int)}
    for i, (cat, chs, vinc) in pessoas.items():
        r["cat"][cat_grupo(cat)] += 1
        if "residente" in (cat or "").lower() or (vinc or "").lower().startswith("residente"): r["res"] += 1
        if prod12(i): r["com"] += 1
        else: r["sem"] += 1
        if chs: r["ch"] += chs
        else: r["sch"] += 1
        if chs and chs >= 20: r["e40"] += chs / 40        # equivalente em 40 h: só informativo, mesma regra da ficha (CHS >= 20)
        r["vinc"][vinc or "sem vínculo informado"] += 1
    r["e40"] = round(r["e40"], 1); r["vinc"] = dict(r["vinc"])
    return r
FT = {}
def _sit(e):    # mesma janela das inconsistências (3 últimos meses completos); INE em duas UBS conta a produção das duas
    if e.get("migrou"): return "mudou de UBS"
    return "com produção" if sum(s3(v) for k, v in e["serie"].items() if k in BASE_REG) or _TOT_INE[e["ine"]] else "sem produção"
_pes_g = defaultdict(dict)
for g in saida_g:
    for u in g["ubs"]:
        pu = {}; sit = {"com produção": 0, "sem produção": 0, "mudou de UBS": 0}
        for e in u["equipes"]:
            if not e["ine"]: continue
            pe = {p["id"]: (p["cat"], p["chs"], VINC.get(p["id"])) for p in e["prof"] if p["lotado"]}
            st = _sit(e); sit[st] += 1
            FT[f"E|{u['cnes']}|{e['ine']}"] = {**linha_ft(pe), "sit": st}
            pu.update(pe)
        ps = {}
        for x in lot_ref.get("UBS:" + u["cnes"], []):
            k = x["cns"] or norm_nome(x["nome"])
            if not k: continue      # sem CNS e sem nome: já contado e pulado acima
            i = _SEQ.get(k) or "s:" + k
            ps[i] = (x["cat"], x["chs"], x.get("vinculo"))
        FT[f"S|{u['cnes']}"] = linha_ft(ps)
        pu.update(ps); lin = linha_ft(pu); lin.update(sit=sit, usem=len(ps)); FT[f"U|{u['cnes']}"] = lin
        _pes_g[g["nome"]].update(pu)
    lin = linha_ft(_pes_g[g["nome"]]); lin.update(usem=sum(FT[f"U|{u['cnes']}"]["usem"] for u in g["ubs"]),
        sit={k: sum(FT[f"U|{u['cnes']}"]["sit"][k] for u in g["ubs"]) for k in ("com produção", "sem produção", "mudou de UBS")}); FT[f"G|{g['nome']}"] = lin
_tudo = {}
for d in _pes_g.values(): _tudo.update(d)
lin = linha_ft(_tudo); lin.update(usem=sum(v["usem"] for k, v in FT.items() if k.startswith("G|")), sit={k: sum(v["sit"][k] for kk, v in FT.items() if kk.startswith("G|")) for k in ("com produção", "sem produção", "mudou de UBS")}); FT["R"] = lin

nominal_prof, nomes_todos = {}, set()
for g in saida_g:
    for u in g["ubs"]:
        for e in u["equipes"]:
            profs = e.pop("prof")
            e["n_prof"] = sum(1 for p in profs if p["ativo"])       # contagem, pública
            if profs: nominal_prof[f"{u['cnes']}|{e['ine'] or 'SEM'}"] = profs
            nomes_todos.update(p["nome"] for p in profs)
# ---------- PIS coletivas (coleta_pis.py): agregados por unidade e equipe (parte aberta) e quem conduz (só bloco cifrado) ----------
def bloco_pis():
    if not (BR / "pis_coletivas.json").exists(): return None, None
    procs = PIS_AGL_7 + PIS_OUTRAS; ip = {n: i for i, (n, _) in enumerate(procs)}
    onde = defaultdict(list)     # CNS embaralhado -> [INE ou "UBS:cnes"]
    for chave, lista in lot_ref.items():
        for x in lista:
            if x["cns"]: onde[x["cns"]].append(chave)
    cnes_de = lambda c: c[4:] if c.startswith("UBS:") else eq_ref.get(c, {}).get("cnes")
    nome_eq = lambda i: eq_ref.get(i, {}).get("nome", i)
    def equipe_provavel(cns, cnes):   # registro sem equipe: mesma regra do cruzar_pis.py -> (situação, INE provável, candidatas)
        achados = onde.get(cns, [])
        if not achados: return f"Não consta na lotação de {RH_ROT}", "", ""
        mesma = [c for c in achados if cnes_de(c) == cnes]
        ines = sorted({c for c in mesma if not c.startswith("UBS:")})
        if not mesma: return "Lotado em outra unidade", "", "; ".join(sorted({titulo(ubs_ref.get(cnes_de(c), {}).get("nome_rh") or "?") for c in achados}))
        if not ines: return "Lotado nesta unidade, sem equipe na lotação", "", ""
        if len(ines) == 1: return "Equipe provável (única na UBS)", ines[0], ""
        esf = [i for i in ines if eq_ref.get(i, {}).get("tipo") == "eSF"]
        if len(esf) == 1: return "Equipe provável (eSF entre várias)", esf[0], "; ".join(map(nome_eq, ines))
        return "Ambígua (mais de uma equipe)", "", "; ".join(map(nome_eq, ines))
    agg, nom, fora = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0]), {}
    for l in L("pis_coletivas"):
        i, p = IX.get(l["compt"]), ip.get(l["proc"])
        if i is None or p is None: continue
        cnes, ine, cns = str(l["cnes"]).zfill(7), ine10(l["ine"]), hc(l.get("cns"))
        if cnes not in APS: fora[cnes] = l.get("ubs") or cnes
        n, q = l["n"] or 0, l["participantes"] or 0
        a = agg[(cnes, ine, p, i)]; a[0] += n; a[1] += q
        chave_p = cns or norm_nome(l.get("nome"))
        if chave_p:
            chave = (pid(chave_p), cnes, ine, titulo(l["nome"]), titulo(l["cat"]) or "Não informado", p, i) + (("", "", "") if ine else equipe_provavel(cns, cnes))
            a = nom[chave]; a[0] += n; a[1] += q
    aberto = {"procs": [[n, r, i < len(PIS_AGL_7)] for i, (n, r) in enumerate(procs)],
              "linhas": [[*k, *v] for k, v in sorted(agg.items())],                       # [cnes, ine, prática, mês, atividades, participações]
              "eqs": sorted([ine, e["cnes"], e["tipo"]] for ine, e in eq_ref.items() if e["cnes"] in APS),   # denominador do Indicador 003
              "fora": fora}
    # [id, cnes, ine, nome, categoria, prática, mês, atividades, participações, situação, INE provável, candidatas]
    return aberto, [[*k[:7], *v, *k[7:]] for k, v in sorted(nom.items())]
PIS, PIS_NOM = bloco_pis()

GERADO = dt.datetime.now(BRT).replace(tzinfo=None).isoformat(timespec="minutes")   # sempre hora de Brasília
if EM_CI:
    _h = AQUI.parent / "historico_consolidacao.csv"
    _at = regiao.get("atend", zeros())
    with open(_h, "a", encoding="utf-8", newline="") as _fh:
        if _h.stat().st_size == 0: _fh.write("gerado_em,mes,atendimentos_regiao\n")
        for _i in range(max(NM - 3, 0), NM): _fh.write(f"{GERADO},{MESES[_i]},{_at[_i]}\n")
ivt_nominal = {"eq": ivt_eq, "ubs": ivt_ubs, "sem": IVT_SEM, "fonte": "IVT-APSDF 2024 (Nota Técnica 5/2024 SES/SAIS/COAPS)"} if IVT else None
nominal = {"gerado": GERADO, "prof": nominal_prof, "alertas": alertas_nominais, "incons": incons, "ft": FT, "ivt": ivt_nominal, "pis": PIS_NOM}
nomes_todos.update(x[3] for x in PIS_NOM or ())
if any("mat" in p or "cns" in p for l in nominal_prof.values() for p in l):
    raise SystemExit("TRAVA: matrícula ou CNS no bloco dos gestores. Esses campos não fazem parte do painel. Nada foi gravado.")

painel = {
    "gerado": GERADO, "meses": MESES, "ultimo_mes_completo": ULT,
    "mes_parcial": MES_PARCIAL if MESES[-1] == MES_PARCIAL else None,
    "fonte": f"InfoSaúde-DF · Sala de Situação · Atenção Primária (SES-DF); lotação: RH APS Norte {RH_ROT}", "rh_rot": RH_ROT,
    "indicadores": {k: {"nome": v[0].strip(), "sub": v[0].startswith(" "), "unidade": v[1], "nivel": v[2], "grp": GRP[k]} for k, v in IND.items()},
    "regiao": regiao, "tipo_ubs": {"cortes": [C1, C2], "rot": PORTE_ROT, "comp": CAD_COMP, "n": len(_cads)}, "razao": RAZAO, "regioes": REGIOES, "usuarios": USUARIOS, "pis": PIS, "gsaps": saida_g, "alertas": alertas, "restrito": bool(SENHA),
    "fora_da_aps": {k: v for k, v in sorted(fora_aps.items(), key=lambda t: -sum(t[1]))[:12]},
}
publico = json.dumps(painel, ensure_ascii=False, separators=(",", ":"))

# trava: nada nominal no que é público (nome de servidor, sequência longa de dígitos, campos do bloco nominal)
_pub_norm = norm_nome(publico); _html = (RAIZ / "site" / "index.html").read_text("utf-8") if (RAIZ / "site" / "index.html").exists() else ""
_html_norm = norm_nome(_html)
_vaz = sorted(n for n in nomes_todos if len(norm_nome(n)) >= 10 and " " in n and (norm_nome(n) in _pub_norm or norm_nome(n) in _html_norm))
if _vaz: raise SystemExit(f"TRAVA: {len(_vaz)} nome(s) de servidor apareceriam na parte pública (ex.: equipe ou unidade com o mesmo texto de um nome). Nada foi gravado.")
if re.search(r"(?<![0-9.])[0-9]{11,}", publico): raise SystemExit("TRAVA: sequência de 11 ou mais dígitos na parte pública (pode ser CNS ou CPF). Nada foi gravado.")
if re.search(r'(?<![a-z])ivt(?![a-z])', publico, re.I) or '"ft":' in publico or '"vinc"' in publico: raise SystemExit("TRAVA: IVT ou quadro de força de trabalho na parte pública. Nada foi gravado.")
if '"prof":' in publico or '"mat":' in publico or '"cns":' in publico or '"nome_rh":' in publico: raise SystemExit("TRAVA: campo nominal na parte pública. Nada foi gravado.")

(RAIZ / "dados").mkdir(exist_ok=True)
(RAIZ / "dados" / "painel.json").write_text(publico, "utf-8")
(RAIZ / "site").mkdir(exist_ok=True)   # mesmo conteúdo como script, para a página abrir direto do arquivo (file://) sem servidor
(RAIZ / "site" / "painel.js").write_text("window.PAINEL=" + publico + ";", "utf-8")
_nom_js = RAIZ / "site" / "nominal.js"; _nom_claro = RAIZ / "dados" / "nominal.json"
if SENHA:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM     # só quando há senha: sem ela o montar não exige o pacote
    chave = hashlib.pbkdf2_hmac("sha256", unicodedata.normalize("NFC", SENHA).encode("utf-8"), bytes.fromhex(SAL_SENHA), ITERACOES, 32)
    iv = os.urandom(12)
    claro = gzip.compress(json.dumps(nominal, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)
    ct = AESGCM(chave).encrypt(iv, claro, b"aps-norte-v1")
    b64 = lambda b: base64.b64encode(b).decode()
    _nom_js.write_text("window.NOMINAL=" + json.dumps({"v": 1, "it": ITERACOES, "sal": b64(bytes.fromhex(SAL_SENHA)), "iv": b64(iv), "ct": b64(ct), "gerado": GERADO}) + ";", "utf-8")
else:
    if _nom_js.exists(): _nom_js.unlink()
    print("AVISO: senha dos gestores não configurada (APS_SENHA ou coleta/senha.local). O painel saiu SÓ com a parte pública, sem lista de profissionais.")
if EM_CI:
    if _nom_claro.exists(): _nom_claro.unlink()
else:   # cópia em claro só no computador dela (pasta dados/, fora do git): usada pelos testes
    _nom_claro.write_text(json.dumps(nominal, ensure_ascii=False, separators=(",", ":")), "utf-8")

# resumo para conferência
n_eq = sum(len(u["equipes"]) for g in saida_g for u in g["ubs"]); n_pr = sum(len(l) for l in nominal_prof.values())
print(f"{len(saida_g)} GSAPs | {sum(len(g['ubs']) for g in saida_g)} UBS | {n_eq} equipes | {n_pr} profissionais | {len(alertas)} alertas | último mês completo {ULT}")
print("atendimentos região (últimos 4):", regiao["atend"][-4:], "| só APS (excl. hospitais):", f"hospitais/outros fora da APS em {ULT}: {sum(v[IU] for v in fora_aps.values())}")
print("inconsistências por tipo:", {t: sum(1 for x in incons if x["tipo"] == t) for t in sorted({x["tipo"] for x in incons})})
print("alertas por tipo:", {t: sum(1 for a in alertas if a["tipo"] == t) for t in sorted({a['tipo'] for a in alertas})})
for a in alertas[:12]: print(" -", a["nivel"], "|", a["caminho"], "|", a["texto"])   # texto público, sem nomes
print("porte (cortes de população cadastrada):", C1, C2, "| UBS por porte:", dict(Counter(u["porte"] for u in _ubs_l)))
print("zona (UBS):", dict(Counter(u["zona"] for u in _ubs_l)),
      "| equipes por zona:", dict(Counter(e.get("zona") for u in _ubs_l for e in u["equipes"] if e["tipo"] == "eSF")))
print("IVT: eSF casadas", len(ivt_eq), "de", len(IVT), "no arquivo; INE do arquivo sem eSF na lotação atual:", len(IVT_FORA),
      "| eSF sem IVT:", sum(v["sem"] for v in ivt_ubs.values()), "| por faixa (equipes):", dict(Counter(v[1] for v in ivt_eq.values())),
      "| UBS por faixa mais frequente:", dict(Counter(v["faixa"] or ("empate" if v["empate"] else "sem IVT") for v in ivt_ubs.values())))
if PIS: print("PIS: linhas agregadas", len(PIS["linhas"]), "| atividades em 12 meses:", sum(x[4] for x in PIS["linhas"] if IU - 11 <= x[3] <= IU), "| unidades fora das UBS:", len(PIS["fora"]))
else: print("AVISO: dados/brutos/pis_coletivas.json ausente (rode coleta_pis.py): o painel saiu sem a aba PIS.")
print("bloco nominal:", f"cifrado em site/nominal.js ({round(_nom_js.stat().st_size / 1e6, 2)} MB)" if SENHA else "NÃO gerado (sem senha)")
print("tamanho:", round((RAIZ / "dados" / "painel.json").stat().st_size / 1e6, 2), "MB")
if any(SEM_IDENTIFICACAO.values()):
    print("linhas puladas por não terem CNS nem nome:", SEM_IDENTIFICACAO)
