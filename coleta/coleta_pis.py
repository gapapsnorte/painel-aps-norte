"""Coleta de PIS (práticas integrativas) coletivas no InfoSaúde, Região Norte, desde 2022-01.
Saída: ../dados/brutos/pis_coletivas.json (profissional x equipe x procedimento x mês; CNS embaralhado)
       ../dados/brutos/pis_praticas.json  (equipe x "prática em saúde" da ficha x mês; sem profissional)
Uso: python coleta_pis.py [AAAA-MM inicial]. Separado de coleta.py de propósito: não mexe no que está publicado.
O painel traz o NOME do procedimento SIGTAP (i_procedimento), não o código; A lista de procedimentos (e as 7 modalidades do Indicador 003 do AGL) está em comum.py."""
import json, sys, time
from pbi_lib import Painel, col, conta, soma, lit_txt, lit_int, em
from sigilo import embaralhar_linhas, pepper
from comum import OUT, URL, TETO, hoje_brt, mes_where, PIS_AGL_7, PIS_OUTRAS

pepper()
inicio = next((a for a in sys.argv[1:] if not a.startswith("--")), "2022-01")
hoje = hoje_brt(); a0, m0 = map(int, inicio.split("-"))
meses = []
a, m = a0, m0
while (a, m) <= (hoje.year, hoje.month):
    meses.append((a, m)); a, m = (a + (m == 12), m % 12 + 1)

p = Painel(URL["Atividade Coletiva na APS"])
reg = em(col("f", "i_desc_regiao_saude"), [lit_txt("Região Norte")])
por_proc, por_prat = [], []
t0 = time.time()
for a, m in meses:
    tempo = mes_where("f", "i_ano_compt", "i_mes_compt", a, m)
    r = p.consulta({"f": "fDados"},
        [("cnes", col("f", "i_estab_cnes")), ("ubs", col("f", "i_sigla_estab_cnes")), ("ine", col("f", "i_ine")), ("cns", col("f", "i_nu_cns")),
         ("nome", col("f", "i_no_profissional")), ("cat", col("f", "i_categoria_profissional")), ("proc", col("f", "i_procedimento")),
         ("n", conta("f", "i_id_fato")), ("participantes", soma("f", "i_qtd_participantes"))],
        [reg] + tempo + [em(col("f", "i_procedimento"), [lit_txt(x) for x, _ in PIS_AGL_7 + PIS_OUTRAS])], limite=TETO)
    if len(r) >= TETO: raise RuntimeError(f"pis {a}-{m:02d}: {len(r)} linhas = teto")
    for l in r: l["compt"] = f"{a}-{m:02d}"
    por_proc += r
    r = p.consulta({"f": "fDados", "pr": "fPratica_saude"},
        [("cnes", col("f", "i_estab_cnes")), ("ubs", col("f", "i_sigla_estab_cnes")), ("ine", col("f", "i_ine")),
         ("prat", col("pr", "i_pratica_saude")), ("n", conta("f", "i_id_fato"))], [reg] + tempo, limite=TETO)
    if len(r) >= TETO: raise RuntimeError(f"pis_praticas {a}-{m:02d}: {len(r)} linhas = teto")
    for l in r: l["compt"] = f"{a}-{m:02d}"
    por_prat += r
if not por_proc: raise RuntimeError("pis_coletivas: coleta vazia (coluna ou filtro mudou no InfoSaúde?)")
(OUT / "pis_coletivas.json").write_text(json.dumps(embaralhar_linhas(por_proc), ensure_ascii=False), "utf-8")
(OUT / "pis_praticas.json").write_text(json.dumps(por_prat, ensure_ascii=False), "utf-8")
print(f"[pis] {len(por_proc)} linhas por procedimento, {len(por_prat)} por prática, {len(meses)} meses em {time.time()-t0:.0f}s")
