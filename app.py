import io
import os
import time
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import quote_plus

import pandas as pd
import requests
import streamlit as st

# ==============================================================================
# CONFIGURAÇÃO DA PÁGINA E DADOS OFICIAIS DE SANTA MARIA DO HERVAL (RS)
# ==============================================================================
st.set_page_config(
    page_title="Fiscaliza Herval V6.4 - Controle Social Completo",
    page_icon="🛡️",
    layout="wide",
)

IBGE_SMH = "4316956"
TSE_SMH = "86207"
TSE_ELEICAO_2024 = "2045202024"
MULTI24_BASE = "https://transparencia.santamariadoherval.rs.gov.br/multi24/sistemas/multi24/webservices"
SICONFI_BASE = "https://apidatalake.tesouro.gov.br/ords/siconfi/tt"
OBRASGOV_URL = "https://api.obrasgov.gestao.gov.br/obrasgov/api/projeto-investimento"
TSE_REST_BASE = "https://divulgacandcontas.tse.jus.br/divulga/rest/v1"
TSE_CDN_CAND_2024 = "https://cdn.tse.jus.br/estatistica/sead/odsele/consulta_cand/consulta_cand_2024.zip"
DADOS_RS_CONVENIOS_ID = "0627e630-e05b-4eaa-bf54-a0b26d9b96b7"

HEADERS_APP = {
    "User-Agent": "FiscalizaHerval/1.0 (controle-social-rs)",
    "Accept": "application/json, text/plain, */*",
}

HEADERS_BROWSER = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
}

ORGAOS = {
    "Prefeitura Municipal de Santa Maria do Herval": {
        "cnpj": "91995373000103",
        "tce_rs": "70800",
        "poder_rgf": "E",
    },
    "Câmara Municipal de Vereadores": {
        "cnpj": "29490610000100",
        "tce_rs": "70801",
        "poder_rgf": "L",
    },
}

CIDADES_COMPARACAO_FALLBACK = {
    "Santa Maria do Herval": "4316956",
    "Morro Reuter": "4312476",
    "Picada Café": "4314423",
    "Presidente Lucena": "4315149",
}

MODALIDADES_PNCP = {
    4: "Concorrência - Eletrônica",
    5: "Concorrência - Presencial",
    6: "Pregão - Eletrônico",
    7: "Pregão - Presencial",
    8: "Dispensa de Licitação",
    9: "Inexigibilidade",
    12: "Credenciamento",
}

PALAVRAS_SENSIVEIS = [
    ("Diárias / Viagens", ["DIARIA", "DIÁRIA", "PASSAGEM", "HOSPEDAGEM"]),
    ("Dispensas / Inexigibilidades", ["DISPENSA", "INEXIGIBIL"]),
    ("Aditivos / Reajustes", ["ADITIVO", "REAJUSTE", "REEQUILIBRIO", "REEQUILÍBRIO", "PRORROGACAO", "PRORROGAÇÃO"]),
    ("Contratação Emergencial", ["EMERGENC", "CALAMIDADE"]),
    ("Combustíveis / Manutenção Frota", ["COMBUST", "GASOLINA", "DIESEL", "OLEO", "ÓLEO"]),
    ("Locações / Aluguéis", ["LOCACAO", "LOCAÇÃO", "ALUGUEL"]),
]

TERMOS_OBRAS = "OBRA|PAVIMENT|ASFALT|REFORMA|CONSTRU|ENGENHAR|PONTE|DRENAGEM|CALCAMENTO|CALÇAMENTO|ESCOLA|UBS|GINASIO|GINÁSIO|INFRAESTRUTURA"

FUNCOES_PRINCIPAIS = {
    "LEGISLATIVA": "Legislativa (Câmara)",
    "ADMINISTRAÇÃO": "Administração",
    "ADMINISTRACAO": "Administração",
    "SEGURANÇA PÚBLICA": "Segurança Pública",
    "SEGURANCA PUBLICA": "Segurança Pública",
    "ASSISTÊNCIA SOCIAL": "Assistência Social",
    "ASSISTENCIA SOCIAL": "Assistência Social",
    "PREVIDÊNCIA SOCIAL": "Previdência Social",
    "PREVIDENCIA SOCIAL": "Previdência Social",
    "SAÚDE": "Saúde",
    "SAUDE": "Saúde",
    "EDUCAÇÃO": "Educação",
    "EDUCACAO": "Educação",
    "CULTURA": "Cultura",
    "URBANISMO": "Urbanismo / Infraestrutura",
    "HABITAÇÃO": "Habitação",
    "HABITACAO": "Habitação",
    "SANEAMENTO": "Saneamento",
    "GESTÃO AMBIENTAL": "Meio Ambiente",
    "GESTAO AMBIENTAL": "Meio Ambiente",
    "AGRICULTURA": "Agricultura",
    "INDÚSTRIA": "Indústria e Comércio",
    "COMÉRCIO E SERVIÇOS": "Comércio e Serviços",
    "TRANSPORTE": "Transporte / Estradas",
    "DESPORTO E LAZER": "Esporte e Lazer",
    "ENCARGOS ESPECIAIS": "Encargos / Dívidas",
}


# ==============================================================================
# UTILITÁRIOS
# ==============================================================================
def obter_chave_cgu_salva() -> str:
    try:
        return str(st.secrets.get("CGU_API_KEY", "")).strip()
    except Exception:
        return str(os.environ.get("CGU_API_KEY", "")).strip()


def formatar_reais(valor):
    if pd.isna(valor) or valor is None:
        return "R$ 0,00"
    try:
        return f"R$ {float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "R$ 0,00"


def limpar_digitos(texto) -> str:
    return "".join(filter(str.isdigit, str(texto or "")))


def normalizar_documento(texto) -> str:
    d = limpar_digitos(texto)
    if 12 <= len(d) <= 14:
        return d.zfill(14)
    return d


def converter_numero(texto) -> float:
    if texto is None or str(texto).strip() == "":
        return 0.0
    if isinstance(texto, (int, float)):
        return float(texto)
    s = str(texto).strip()
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except Exception:
        return 0.0


def encontrar_coluna(df: pd.DataFrame, candidatas: list):
    cols_upper = {c.upper(): c for c in df.columns}
    for cand in candidatas:
        if cand.upper() in cols_upper:
            return cols_upper[cand.upper()]
    return None


def montar_link_pncp(numero_controle: str, tipo: str = "contratos") -> str:
    try:
        parte_esq, ano = numero_controle.split("/")
        cnpj, _, seq = parte_esq.split("-")
        return f"https://pncp.gov.br/app/{tipo}/{cnpj}/{ano}/{int(seq)}"
    except Exception:
        return "https://pncp.gov.br/app/"


def ler_csv_do_zip(zf: zipfile.ZipFile, nome_arquivo: str) -> pd.DataFrame:
    with zf.open(nome_arquivo) as f:
        conteudo = f.read()
    for enc in ("utf-8", "latin1"):
        try:
            return pd.read_csv(
                io.BytesIO(conteudo),
                sep=None,
                engine="python",
                encoding=enc,
                dtype=str,
                on_bad_lines="skip",
            )
        except Exception:
            continue
    return pd.DataFrame()


def ler_arquivo_tcers_enviado(arquivo, alvo_preferido: str = "") -> pd.DataFrame:
    if arquivo is None:
        return pd.DataFrame()
    nome = arquivo.name.lower()
    raw = arquivo.getvalue()
    if nome.endswith(".zip"):
        zf = zipfile.ZipFile(io.BytesIO(raw))
        csvs = [n for n in zf.namelist() if n.upper().endswith(".CSV")]
        if not csvs:
            return pd.DataFrame()
        if alvo_preferido:
            cand = [
                n for n in csvs
                if alvo_preferido in os.path.basename(n).upper()
                and not any(x in n.upper() for x in ["ITEM", "LOTE", "EVENTO", "DOCUMENTO", "ALTERACAO", "DOTACAO", "RESPONSAVEL", "MEMBRO"])
            ]
            alvo = cand[0] if cand else max(csvs, key=lambda n: zf.getinfo(n).file_size)
        else:
            alvo = max(csvs, key=lambda n: zf.getinfo(n).file_size)
        df_main = ler_csv_do_zip(zf, alvo)
        arq_pessoas = next((n for n in csvs if os.path.basename(n).upper() == "PESSOAS.CSV"), None)
        if arq_pessoas and not df_main.empty:
            df_pes = ler_csv_do_zip(zf, arq_pessoas)
            col_dm = encontrar_coluna(df_main, ["NR_DOCUMENTO_CONTRATADO", "NR_DOCUMENTO", "CNPJ_CONTRATADO", "CPF_CNPJ"])
            col_dp = encontrar_coluna(df_pes, ["NR_DOCUMENTO", "CPF_CNPJ"])
            col_np = encontrar_coluna(df_pes, ["NM_PESSOA", "NO_PESSOA", "RAZAO_SOCIAL"])
            if col_dm and col_dp and col_np:
                df_main["_DOC_LIMPO"] = df_main[col_dm].apply(normalizar_documento)
                p = df_pes[[col_dp, col_np]].copy()
                p["_DOC_LIMPO"] = p[col_dp].apply(normalizar_documento)
                p = p.drop_duplicates(subset=["_DOC_LIMPO"])
                df_main = df_main.merge(p[["_DOC_LIMPO", col_np]], on="_DOC_LIMPO", how="left")
        return df_main
    else:
        for enc in ("utf-8", "latin1"):
            try:
                return pd.read_csv(io.BytesIO(raw), sep=None, engine="python", encoding=enc, dtype=str, on_bad_lines="skip")
            except Exception:
                continue
    return pd.DataFrame()


@st.cache_data(ttl=86400, show_spinner=False)
def buscar_municipios_rs_ibge():
    url = "https://servicodados.ibge.gov.br/api/v1/localidades/estados/RS/municipios"
    try:
        resp = requests.get(url, headers=HEADERS_APP, timeout=15)
        if resp.status_code == 200:
            lista = resp.json()
            mapa = {item["nome"]: str(item["id"]) for item in lista if item.get("nome") and item.get("id")}
            if mapa:
                return dict(sorted(mapa.items(), key=lambda x: x[0]))
    except Exception:
        pass
    return CIDADES_COMPARACAO_FALLBACK


# ==============================================================================
# COLETOR ESTADUAL RS: DADOS.RS.GOV.BR (API CKAN — CONVÊNIOS & PARCERIAS)
# ==============================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def buscar_recursos_convenios_dados_rs():
    """Consulta a API CKAN oficial do Estado do RS para descobrir os ZIPs mais recentes."""
    url = f"https://dados.rs.gov.br/api/3/action/package_show?id={DADOS_RS_CONVENIOS_ID}"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=20)
        if resp.status_code != 200:
            return [], f"Dados RS retornou HTTP {resp.status_code}"
        res_list = resp.json().get("result", {}).get("resources", [])
        uteis = [
            r for r in res_list
            if str(r.get("format", "")).lower() in ("zip/csv", "csv/zip", "zip", "csv")
            and any(k in str(r.get("name", "")).upper() for k in ["DESPESA", "PARCERIA"])
        ]
        return uteis, ""
    except Exception as e:
        return [], str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def baixar_e_filtrar_recurso_dados_rs(url_zip: str, filtro_texto: str = "SANTA MARIA DO HERVAL", cnpj_pref: str = "91995373000103"):
    """Baixa ZIP do Dados RS e lê em blocos leves filtrando apenas Santa Maria do Herval."""
    try:
        resp = requests.get(url_zip, headers=HEADERS_BROWSER, timeout=60)
        if resp.status_code != 200:
            return pd.DataFrame(), f"HTTP {resp.status_code}"

        raw = resp.content
        if url_zip.lower().endswith(".zip") or raw[:2] == b"PK":
            zf = zipfile.ZipFile(io.BytesIO(raw))
            csvs = [n for n in zf.namelist() if n.upper().endswith(".CSV")]
            if not csvs:
                return pd.DataFrame(), "Nenhum CSV encontrado dentro do ZIP estadual."
            alvo = max(csvs, key=lambda n: zf.getinfo(n).file_size)
            stream_bytes = zf.open(alvo).read()
        else:
            stream_bytes = raw

        partes = []
        for enc in ("utf-8", "latin1"):
            try:
                for ch in pd.read_csv(
                    io.BytesIO(stream_bytes), sep=None, engine="python", encoding=enc,
                    dtype=str, chunksize=25000, on_bad_lines="skip",
                ):
                    masc = ch.astype(str).apply(
                        lambda s: s.str.contains(filtro_texto, case=False, na=False) | s.str.contains(cnpj_pref, na=False)
                    ).any(axis=1)
                    if masc.any():
                        partes.append(ch[masc])
                break
            except UnicodeDecodeError:
                partes = []
                continue

        return (pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()), ""
    except Exception as e:
        return pd.DataFrame(), str(e)


# ==============================================================================
# CONSULTA DE CNPJ COM 3 CAMADAS (BRASILAPI -> MINHA RECEITA -> CNPJ.WS)
# ==============================================================================
def _normalizar_cnpjws(d: dict) -> dict:
    est = d.get("estabelecimento") or {}
    ativ = est.get("atividade_principal") or {}
    cid = est.get("cidade") or {}
    uf = est.get("estado") or {}
    mot = est.get("motivo_situacao_cadastral") or {}
    socios_norm = [{"nome_socio": s.get("nome", "")} for s in (d.get("socios") or []) if isinstance(s, dict)]
    return {
        "razao_social": d.get("razao_social", ""),
        "capital_social": d.get("capital_social", 0),
        "descricao_situacao_cadastral": est.get("situacao_cadastral", ""),
        "data_situacao_cadastral": est.get("data_situacao_cadastral", ""),
        "descricao_motivo_situacao_cadastral": mot.get("descricao", "") if isinstance(mot, dict) else str(mot),
        "data_inicio_atividade": est.get("data_inicio_atividade", ""),
        "cnae_fiscal_descricao": ativ.get("descricao", ""),
        "logradouro": est.get("logradouro", ""),
        "numero": est.get("numero", ""),
        "municipio": cid.get("nome", ""),
        "uf": uf.get("sigla", ""),
        "cep": est.get("cep", ""),
        "qsa": socios_norm,
    }


@st.cache_data(ttl=86400, show_spinner=False)
def consultar_cnpj_brasilapi(cnpj: str):
    cnpj_limpo = normalizar_documento(cnpj)
    if len(cnpj_limpo) != 14:
        return None
    try:
        resp = requests.get(f"https://brasilapi.com.br/api/cnpj/v1/{cnpj_limpo}", headers=HEADERS_APP, timeout=12)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    try:
        resp2 = requests.get(f"https://minhareceita.org/{cnpj_limpo}", headers=HEADERS_APP, timeout=12)
        if resp2.status_code == 200:
            return resp2.json()
    except Exception:
        pass
    try:
        resp3 = requests.get(f"https://publica.cnpj.ws/cnpj/{cnpj_limpo}", headers=HEADERS_APP, timeout=12)
        if resp3.status_code == 200:
            return _normalizar_cnpjws(resp3.json())
    except Exception:
        pass
    return None


# ==============================================================================
# COLETORES: OBRASGOV, TSE & QUERIDO DIÁRIO
# ==============================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def buscar_obrasgov_rs(max_paginas: int = 5):
    todos = []
    erro = ""
    for pag in range(max_paginas):
        try:
            resp = requests.get(
                OBRASGOV_URL,
                params={"uf": "RS", "pagina": pag, "tamanhoDaPagina": 100},
                headers=HEADERS_BROWSER,
                timeout=20,
            )
            if resp.status_code != 200:
                if pag == 0:
                    erro = f"HTTP {resp.status_code}"
                break
            dados = resp.json()
            lista = dados if isinstance(dados, list) else dados.get("content", dados.get("data", []))
            if not lista:
                break
            todos.extend(lista)
            if isinstance(dados, dict) and dados.get("last") is True:
                break
            if len(lista) < 100:
                break
        except Exception as e:
            if pag == 0:
                erro = str(e)
            break
    return todos, erro


def formatar_obras_para_tabela(lista_obras: list):
    linhas = []
    for o in lista_obras:
        tomadores = o.get("tomadores") or []
        executores = o.get("executores") or []
        nomes_tom = ", ".join([str(t.get("nome", "")) for t in tomadores if isinstance(t, dict) and t.get("nome")])
        nomes_exec = ", ".join([str(e.get("nome", "")) for e in executores if isinstance(e, dict) and e.get("nome")])
        fontes = o.get("fontesDeRecurso") or []
        val_prev = sum([converter_numero(f.get("valorInvestimentoPrevisto")) for f in fontes if isinstance(f, dict)])
        if val_prev == 0:
            val_prev = converter_numero(o.get("valorPrevisto") or o.get("valorTotal"))
        linhas.append({
            "Situação": o.get("situacao", "N/D"),
            "Nome da Obra / Projeto": o.get("nome", ""),
            "Valor Previsto": val_prev,
            "Tomador / Beneficiário": nomes_tom or str(o.get("municipio", "")),
            "Executor": nomes_exec,
            "Início Previsto": str(o.get("dataInicialPrevista", ""))[:10],
            "Término Previsto": str(o.get("dataFinalPrevista", ""))[:10],
            "Descrição": str(o.get("descricao", ""))[:220],
            "ID Único": o.get("idUnico", ""),
            "_RAW": str(o).upper(),
        })
    return pd.DataFrame(linhas)


@st.cache_data(ttl=86400, show_spinner=False)
def buscar_candidatos_tse_2024(cod_tse: str = TSE_SMH):
    cargos = [(11, "Prefeito"), (12, "Vice-Prefeito"), (13, "Vereador")]
    todos = []
    bloqueio_waf = False

    for cod_cargo, nome_cargo in cargos:
        url = f"{TSE_REST_BASE}/candidatura/listar/2024/{cod_tse}/{TSE_ELEICAO_2024}/{cod_cargo}/candidatos"
        try:
            resp = requests.get(url, headers=HEADERS_BROWSER, timeout=15)
            if resp.status_code == 403:
                bloqueio_waf = True
                break
            if resp.status_code != 200:
                continue
            dados = resp.json()
            for c in dados.get("candidatos", []):
                partido = c.get("partido") or {}
                todos.append({
                    "Cargo": nome_cargo,
                    "cod_cargo": cod_cargo,
                    "id": c.get("id"),
                    "Número": c.get("numero"),
                    "Nome na Urna": c.get("nomeUrna", ""),
                    "Nome Completo": c.get("nomeCompleto", ""),
                    "Partido": partido.get("sigla", ""),
                    "num_partido": partido.get("numero", ""),
                    "Resultado": c.get("descricaoTotalizacao", ""),
                    "Situação": c.get("descricaoSituacao", ""),
                    "Total Bens Declarados": converter_numero(c.get("totalDeBens")),
                    "Link TSE": f"https://divulgacandcontas.tse.jus.br/divulga/#/candidato/RS/{cod_tse}/{TSE_ELEICAO_2024}/{c.get('id')}",
                })
        except Exception:
            bloqueio_waf = True
            break

    if todos and not bloqueio_waf:
        return pd.DataFrame(todos), "API ao vivo do TSE", ""

    try:
        r_zip = requests.get(TSE_CDN_CAND_2024, headers=HEADERS_BROWSER, timeout=90)
        if r_zip.status_code != 200:
            return pd.DataFrame(), "", f"CDN TSE (cdn.tse.jus.br) retornou HTTP {r_zip.status_code}"

        zf = zipfile.ZipFile(io.BytesIO(r_zip.content))
        arq_rs = next((n for n in zf.namelist() if "RS" in n.upper() and n.upper().endswith(".CSV")), None)
        if not arq_rs:
            return pd.DataFrame(), "", "Arquivo do RS não encontrado no ZIP do TSE."

        partes_smh = []
        cols_usar = [
            "SG_UE", "DS_CARGO", "CD_CARGO", "SQ_CANDIDATO", "NR_CANDIDATO",
            "NM_URNA_CANDIDATO", "NM_CANDIDATO", "SG_PARTIDO", "NR_PARTIDO",
            "DS_SIT_TOT_TURNO", "DS_SITUACAO_CANDIDATURA", "DS_OCUPACAO",
        ]
        with zf.open(arq_rs) as f:
            for chunk in pd.read_csv(
                f, sep=";", encoding="latin1", dtype=str, chunksize=20000,
                usecols=lambda c: c in cols_usar, on_bad_lines="skip",
            ):
                filtro = chunk[chunk["SG_UE"].astype(str).str.strip().str.lstrip("0") == cod_tse.lstrip("0")]
                if not filtro.empty:
                    partes_smh.append(filtro)

        if not partes_smh:
            return pd.DataFrame(), "", f"Nenhum candidato encontrado para UE {cod_tse}."

        df_rs = pd.concat(partes_smh, ignore_index=True)
        linhas = []
        for _, r in df_rs.iterrows():
            sq = str(r.get("SQ_CANDIDATO", "")).strip()
            linhas.append({
                "Cargo": str(r.get("DS_CARGO", "")).title(),
                "cod_cargo": int(r.get("CD_CARGO", 13)) if str(r.get("CD_CARGO", "")).isdigit() else 13,
                "id": sq,
                "Número": r.get("NR_CANDIDATO", ""),
                "Nome na Urna": r.get("NM_URNA_CANDIDATO", ""),
                "Nome Completo": r.get("NM_CANDIDATO", ""),
                "Partido": r.get("SG_PARTIDO", ""),
                "num_partido": r.get("NR_PARTIDO", ""),
                "Resultado": r.get("DS_SIT_TOT_TURNO", ""),
                "Situação": r.get("DS_SITUACAO_CANDIDATURA", ""),
                "Ocupação": r.get("DS_OCUPACAO", ""),
                "Link TSE": f"https://divulgacandcontas.tse.jus.br/divulga/#/candidato/RS/{cod_tse}/{TSE_ELEICAO_2024}/{sq}",
            })
        return pd.DataFrame(linhas), "Dados Abertos TSE (cdn.tse.jus.br)", ""
    except Exception as e:
        return pd.DataFrame(), "", f"Erro ao consultar TSE: {e}"


@st.cache_data(ttl=3600, show_spinner=False)
def verificar_cobertura_querido_diario(ibge: str):
    erros = []
    for base in ["https://api.queridodiario.org.br", "https://queridodiario.ok.org.br/api"]:
        try:
            r = requests.get(
                f"{base}/gazettes",
                params={"territory_ids": ibge, "size": 1},
                headers=HEADERS_APP,
                timeout=15,
            )
            if r.status_code == 200:
                total = int(r.json().get("total_gazettes", 0))
                return True, base, total, ""
            erros.append(f"{base}: HTTP {r.status_code}")
        except Exception as e:
            erros.append(f"{base}: {type(e).__name__}")
    return False, "", 0, f"API indisponível ({' | '.join(erros)})."


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_diarios_querido_diario(base_url: str, ibge: str, termo: str, dt_ini: date, dt_fim: date):
    params = {
        "territory_ids": ibge,
        "querystring": termo,
        "published_since": dt_ini.strftime("%Y-%m-%d"),
        "published_until": dt_fim.strftime("%Y-%m-%d"),
        "excerpt_size": 500,
        "number_of_excerpts": 3,
        "size": 20,
        "sort_by": "descending_date",
    }
    try:
        r = requests.get(f"{base_url}/gazettes", params=params, headers=HEADERS_APP, timeout=20)
        if r.status_code == 200:
            return r.json().get("gazettes", []), ""
        return [], f"HTTP {r.status_code}"
    except Exception as e:
        return [], str(e)


# ==============================================================================
# COLETORES: SICONFI
# ==============================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def buscar_extrato_siconfi(ibge: str, ano: int):
    url = f"{SICONFI_BASE}/extrato_entregas"
    try:
        resp = requests.get(url, params={"id_ente": ibge, "an_referencia": int(ano)}, headers=HEADERS_APP, timeout=25)
        if resp.status_code != 200:
            return pd.DataFrame()
        return pd.DataFrame(resp.json().get("items", []))
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_rreo_completo_siconfi(ibge: str, ano: int):
    df_ext = buscar_extrato_siconfi(ibge, ano)
    periodos_tentar = [6, 5, 4, 3, 2, 1]
    tipos_tentar = ["RREO Simplificado", "RREO"]

    if not df_ext.empty and "entregavel" in df_ext.columns and "periodo" in df_ext.columns:
        rreo_rows = df_ext[df_ext["entregavel"].astype(str).str.upper().str.contains("RREO", na=False)]
        if not rreo_rows.empty:
            p_max = pd.to_numeric(rreo_rows["periodo"], errors="coerce").max()
            if pd.notna(p_max) and int(p_max) in [1, 2, 3, 4, 5, 6]:
                p_int = int(p_max)
                periodos_tentar = [p_int] + [p for p in periodos_tentar if p != p_int]
            ent_txt = " ".join(rreo_rows["entregavel"].astype(str).tolist())
            if "Simplificado" not in ent_txt:
                tipos_tentar = ["RREO", "RREO Simplificado"]

    url = f"{SICONFI_BASE}/rreo"
    for per in periodos_tentar:
        for tipo_dem in tipos_tentar:
            todos_itens = []
            offset = 0
            try:
                while True:
                    params = {"an_exercicio": int(ano), "nr_periodo": per, "co_tipo_demonstrativo": tipo_dem, "id_ente": ibge, "offset": offset}
                    resp = requests.get(url, params=params, headers=HEADERS_APP, timeout=30)
                    if resp.status_code != 200:
                        break
                    dados = resp.json()
                    itens = dados.get("items", [])
                    if not itens:
                        break
                    todos_itens.extend(itens)
                    if not dados.get("hasMore", False):
                        break
                    offset += len(itens)
                if todos_itens:
                    return pd.DataFrame(todos_itens), per, tipo_dem, ""
            except Exception as e:
                return pd.DataFrame(), 0, "", str(e)
    return pd.DataFrame(), 0, "", f"Nenhum RREO ou RREO Simplificado encontrado no SICONFI para {ano}."


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_rgf_siconfi(ibge: str, ano: int, co_poder: str = "E"):
    df_ext = buscar_extrato_siconfi(ibge, ano)
    combinacoes = [("S", 2), ("S", 1), ("Q", 3), ("Q", 2), ("Q", 1)]
    tipos_tentar = ["RGF Simplificado", "RGF"]

    if not df_ext.empty and "entregavel" in df_ext.columns:
        rgf_rows = df_ext[df_ext["entregavel"].astype(str).str.upper().str.contains("RGF", na=False)]
        if not rgf_rows.empty and "periodicidade" in rgf_rows.columns and "periodo" in rgf_rows.columns:
            rgf_rows = rgf_rows.copy()
            rgf_rows["_p"] = pd.to_numeric(rgf_rows["periodo"], errors="coerce")
            rgf_rows = rgf_rows.sort_values("_p", ascending=False)
            prim = rgf_rows.iloc[0]
            per_tipo = str(prim["periodicidade"]).strip().upper()
            per_num = int(prim["_p"]) if pd.notna(prim["_p"]) else 1
            if per_tipo in ("S", "Q"):
                combinacoes = [(per_tipo, per_num)] + [c for c in combinacoes if c != (per_tipo, per_num)]
            if "Simplificado" not in str(prim["entregavel"]):
                tipos_tentar = ["RGF", "RGF Simplificado"]

    url = f"{SICONFI_BASE}/rgf"
    for p_tipo, p_num in combinacoes:
        for tipo_dem in tipos_tentar:
            try:
                params = {
                    "an_exercicio": int(ano), "in_periodicidade": p_tipo, "nr_periodo": p_num,
                    "co_tipo_demonstrativo": tipo_dem, "no_anexo": "RGF-Anexo 01",
                    "co_esfera": "M", "co_poder": co_poder, "id_ente": ibge,
                }
                resp = requests.get(url, params=params, headers=HEADERS_APP, timeout=30)
                if resp.status_code != 200:
                    continue
                itens = resp.json().get("items", [])
                if itens:
                    return pd.DataFrame(itens), p_tipo, p_num, tipo_dem, ""
            except Exception as e:
                return pd.DataFrame(), "", 0, "", str(e)
    return pd.DataFrame(), "", 0, "", f"Nenhum RGF (Poder {co_poder}) encontrado para {ano}."


def extrair_indicadores_siconfi(df_rreo: pd.DataFrame, df_rgf: pd.DataFrame):
    ind = {
        "pct_educacao": None, "pct_saude": None, "pct_pessoal": None,
        "dtp_valor": None, "rcl_valor": None,
        "df_anexo08": pd.DataFrame(), "df_anexo12": pd.DataFrame(),
        "df_anexo14": pd.DataFrame(), "df_areas": pd.DataFrame(), "df_rgf01": pd.DataFrame(),
    }

    if not df_rreo.empty and "anexo" in df_rreo.columns:
        df_08 = df_rreo[df_rreo["anexo"].astype(str).str.contains("08", na=False)].copy()
        ind["df_anexo08"] = df_08
        if not df_08.empty:
            df_08["_val"] = pd.to_numeric(df_08.get("valor"), errors="coerce")
            cand_ed = df_08[
                (df_08["_val"] > 0) & (df_08["_val"] <= 100)
                & (
                    df_08.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("MÍNIMO|MINIMO|PERCENTUAL|APLICAD", na=False)
                    | df_08.get("cod_conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("PERCENTUAL|MINIMO|MDE", na=False)
                    | df_08.get("coluna", pd.Series(dtype=str)).astype(str).str.contains("%", na=False)
                )
            ]
            if not cand_ed.empty:
                pref = cand_ed[
                    cand_ed.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("25%|MDE|IMPOSTOS|CONSTITUCIONAL", na=False)
                    & ~cand_ed.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("FUNDEB|70%|CRECHE|INFANTIL", na=False)
                ]
                escolhido = pref.iloc[-1] if not pref.empty else cand_ed.iloc[-1]
                ind["pct_educacao"] = float(escolhido["_val"])

        df_12 = df_rreo[df_rreo["anexo"].astype(str).str.contains("12", na=False)].copy()
        ind["df_anexo12"] = df_12
        if not df_12.empty:
            df_12["_val"] = pd.to_numeric(df_12.get("valor"), errors="coerce")
            cand_sa = df_12[
                (df_12["_val"] > 0) & (df_12["_val"] <= 100)
                & (
                    df_12.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("PERCENTUAL|APLICAD|MÍNIMO|MINIMO|LC 141", na=False)
                    | df_12.get("cod_conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("PERCENTUAL|ASPS", na=False)
                    | df_12.get("coluna", pd.Series(dtype=str)).astype(str).str.contains("%", na=False)
                )
            ]
            if not cand_sa.empty:
                pref_sa = cand_sa[cand_sa.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("APLICAD|SAÚDE|SAUDE|ASPS|LC 141|15%", na=False)]
                escolhido_sa = pref_sa.iloc[-1] if not pref_sa.empty else cand_sa.iloc[-1]
                ind["pct_saude"] = float(escolhido_sa["_val"])

        df_03 = df_rreo[df_rreo["anexo"].astype(str).str.contains("03", na=False)].copy()
        if not df_03.empty:
            df_03["_val"] = pd.to_numeric(df_03.get("valor"), errors="coerce")
            cand_rcl = df_03[
                df_03.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("RECEITA CORRENTE LÍQUIDA|RECEITA CORRENTE LIQUIDA", na=False)
                & df_03.get("coluna", pd.Series(dtype=str)).astype(str).str.upper().str.contains("TOTAL|ÚLTIMOS 12|ULTIMOS 12", na=False)
            ]
            if not cand_rcl.empty:
                ind["rcl_valor"] = float(cand_rcl.iloc[0]["_val"])

        df_14 = df_rreo[df_rreo["anexo"].astype(str).str.contains("14", na=False)].copy()
        ind["df_anexo14"] = df_14
        if not df_14.empty:
            df_14["_val"] = pd.to_numeric(df_14.get("valor"), errors="coerce")
            if ind["pct_educacao"] is None:
                c14_ed = df_14[(df_14["_val"] > 0) & (df_14["_val"] <= 100) & df_14.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("ENSINO|MDE|EDUCA", na=False) & df_14.get("coluna", pd.Series(dtype=str)).astype(str).str.contains("%", na=False)]
                if not c14_ed.empty:
                    ind["pct_educacao"] = float(c14_ed.iloc[0]["_val"])
            if ind["pct_saude"] is None:
                c14_sa = df_14[(df_14["_val"] > 0) & (df_14["_val"] <= 100) & df_14.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("SAÚDE|SAUDE|ASPS", na=False) & df_14.get("coluna", pd.Series(dtype=str)).astype(str).str.contains("%", na=False)]
                if not c14_sa.empty:
                    ind["pct_saude"] = float(c14_sa.iloc[0]["_val"])
            if ind["rcl_valor"] is None:
                c14_rcl = df_14[(df_14["_val"] > 1000) & df_14.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("RECEITA CORRENTE LÍQUIDA|RECEITA CORRENTE LIQUIDA", na=False)]
                if not c14_rcl.empty:
                    ind["rcl_valor"] = float(c14_rcl.iloc[0]["_val"])

        df_02 = df_rreo[df_rreo["anexo"].astype(str).str.contains("02", na=False)].copy()
        if not df_02.empty:
            df_02["_val"] = pd.to_numeric(df_02.get("valor"), errors="coerce")
            col_busca = df_02.get("coluna", pd.Series(dtype=str)).astype(str).str.upper()
            df_emp_area = df_02[col_busca.str.contains("DESPESAS EMPENHADAS ATÉ|DESPESAS EMPENHADAS ATE|EMPENHADAS ATÉ", na=False)]
            if df_emp_area.empty:
                df_emp_area = df_02[col_busca.str.contains("EMPENHADAS", na=False)]
            areas_linhas = {}
            for _, r in df_emp_area.iterrows():
                conta_u = str(r.get("conta", "")).strip().upper()
                if conta_u in FUNCOES_PRINCIPAIS and pd.notna(r["_val"]) and r["_val"] > 0:
                    nome_limpo = FUNCOES_PRINCIPAIS[conta_u]
                    if nome_limpo not in areas_linhas:
                        areas_linhas[nome_limpo] = float(r["_val"])
            if areas_linhas:
                df_ar = pd.DataFrame([{"Área": k, "Gasto Empenhado (R$)": v} for k, v in areas_linhas.items()])
                total_ar = df_ar["Gasto Empenhado (R$)"].sum()
                df_ar["A cada R$ 100 gastos"] = (df_ar["Gasto Empenhado (R$)"] / total_ar * 100).round(2) if total_ar > 0 else 0
                ind["df_areas"] = df_ar.sort_values("Gasto Empenhado (R$)", ascending=False)

    if not df_rgf.empty:
        ind["df_rgf01"] = df_rgf.copy()
        df_rgf_c = df_rgf.copy()
        df_rgf_c["_val"] = pd.to_numeric(df_rgf_c.get("valor"), errors="coerce")
        dtp_rows = df_rgf_c[df_rgf_c.get("conta", pd.Series(dtype=str)).astype(str).str.upper().str.contains("DESPESA TOTAL COM PESSOAL", na=False)]
        if not dtp_rows.empty:
            pct_rows = dtp_rows[dtp_rows.get("coluna", pd.Series(dtype=str)).astype(str).str.contains("%", na=False)]
            val_rows = dtp_rows[dtp_rows.get("coluna", pd.Series(dtype=str)).astype(str).str.upper().str.strip() == "VALOR"]
            if not pct_rows.empty and pd.notna(pct_rows.iloc[0]["_val"]):
                ind["pct_pessoal"] = float(pct_rows.iloc[0]["_val"])
            if not val_rows.empty and pd.notna(val_rows.iloc[0]["_val"]):
                ind["dtp_valor"] = float(val_rows.iloc[0]["_val"])
    return ind


# ==============================================================================
# COLETORES: TCE-RS EMPENHOS, LICITACON & BALANCETE
# ==============================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def buscar_empenhos_tcers(ano: int, cod_orgao: str):
    url = f"https://dados.tce.rs.gov.br/dados/municipal/empenhos/{ano}/{cod_orgao}.csv.zip"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=60)
        if resp.status_code != 200:
            return pd.DataFrame(), url, f"HTTP {resp.status_code}"
        zf = zipfile.ZipFile(io.BytesIO(resp.content))
        csvs = [n for n in zf.namelist() if n.upper().endswith(".CSV")]
        if not csvs:
            return pd.DataFrame(), url, "Nenhum CSV encontrado dentro do ZIP."
        alvo = max(csvs, key=lambda n: zf.getinfo(n).file_size)
        return ler_csv_do_zip(zf, alvo), url, ""
    except Exception as e:
        return pd.DataFrame(), url, str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_licitacon_por_orgao(tipo: str, cod_orgao: str):
    url = f"https://dados.tce.rs.gov.br/dados/licitacon/{tipo}/orgao/{cod_orgao}.csv.zip"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=45)
        if resp.status_code != 200:
            return pd.DataFrame(), url, f"HTTP {resp.status_code}"
        zf = zipfile.ZipFile(io.BytesIO(resp.content))
        nomes = zf.namelist()
        alvo = "CONTRATO" if tipo == "contrato" else "LICITAC"
        arq_principal = next(
            (n for n in nomes if n.upper().endswith(".CSV") and alvo in os.path.basename(n).upper()
             and not any(x in n.upper() for x in ["ITEM", "LOTE", "EVENTO", "DOCUMENTO", "ALTERACAO", "DOTACAO", "RESPONSAVEL", "MEMBRO"])),
            None,
        )
        arq_pessoas = next((n for n in nomes if os.path.basename(n).upper() == "PESSOAS.CSV"), None)
        df_main = ler_csv_do_zip(zf, arq_principal) if arq_principal else pd.DataFrame()
        df_pessoas = ler_csv_do_zip(zf, arq_pessoas) if arq_pessoas else pd.DataFrame()

        if not df_main.empty and not df_pessoas.empty:
            col_doc_main = encontrar_coluna(df_main, ["NR_DOCUMENTO_CONTRATADO", "NR_DOCUMENTO", "CNPJ_CONTRATADO", "CPF_CNPJ"])
            col_doc_pes = encontrar_coluna(df_pessoas, ["NR_DOCUMENTO", "CPF_CNPJ"])
            col_nom_pes = encontrar_coluna(df_pessoas, ["NM_PESSOA", "NO_PESSOA", "RAZAO_SOCIAL"])
            if col_doc_main and col_doc_pes and col_nom_pes:
                df_main["_DOC_LIMPO"] = df_main[col_doc_main].apply(normalizar_documento)
                p = df_pessoas[[col_doc_pes, col_nom_pes]].copy()
                p["_DOC_LIMPO"] = p[col_doc_pes].apply(normalizar_documento)
                p = p.drop_duplicates(subset=["_DOC_LIMPO"])
                df_main = df_main.merge(p[["_DOC_LIMPO", col_nom_pes]], on="_DOC_LIMPO", how="left")
        return df_main, url, ""
    except Exception as e:
        return pd.DataFrame(), url, str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_licitacon_consolidado_ano(tipo: str, ano: int, cod_orgao: str):
    url = f"https://dados.tce.rs.gov.br/dados/licitacon/{tipo}/ano/{ano}.csv.zip"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=90)
        if resp.status_code != 200:
            return pd.DataFrame(), url, f"HTTP {resp.status_code}"
        zf = zipfile.ZipFile(io.BytesIO(resp.content))
        nomes = zf.namelist()
        alvo = "CONTRATO" if tipo == "contrato" else "LICITAC"
        arq_principal = next(
            (n for n in nomes if n.upper().endswith(".CSV") and alvo in os.path.basename(n).upper()
             and not any(x in n.upper() for x in ["ITEM", "LOTE", "EVENTO", "DOCUMENTO", "ALTERACAO", "DOTACAO", "RESPONSAVEL", "MEMBRO"])),
            None,
        )
        if not arq_principal:
            return pd.DataFrame(), url, "Arquivo principal não encontrado no ZIP anual."
        df = ler_csv_do_zip(zf, arq_principal)
        col_org = encontrar_coluna(df, ["CD_ORGAO", "COD_ORGAO", "CD_ORGAO_GESTOR"])
        if col_org:
            df = df[df[col_org].astype(str).str.strip() == str(cod_orgao)]
        return df, url, ""
    except Exception as e:
        return pd.DataFrame(), url, str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_balancete_tcers(ano: int, cod_orgao: str):
    url = f"https://dados.tce.rs.gov.br/dados/municipal/balancete-despesa/{ano}/{cod_orgao}.csv"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=45)
        if resp.status_code != 200:
            return pd.DataFrame(), url, f"HTTP {resp.status_code}"
        for enc in ("utf-8", "latin1"):
            try:
                return pd.read_csv(io.BytesIO(resp.content), sep=None, engine="python", encoding=enc, on_bad_lines="skip"), url, ""
            except Exception:
                continue
    except Exception as e:
        return pd.DataFrame(), url, str(e)
    return pd.DataFrame(), url, "Erro de leitura"


# ==============================================================================
# COLETORES: PNCP (/api/search/), EMENDAS PIX, CGU, MULTI24
# ==============================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def buscar_pncp_search(cnpj_orgao: str, tipo_doc: str = "edital"):
    url = "https://pncp.gov.br/api/search/"
    params = {"q": cnpj_orgao, "tipos_documento": tipo_doc, "ordenacao": "-data", "pagina": 1, "tam_pagina": 100}
    try:
        resp = requests.get(url, params=params, headers=HEADERS_BROWSER, timeout=25)
        if resp.status_code != 200:
            return [], f"PNCP Search retornou HTTP {resp.status_code}"
        itens = resp.json().get("items", [])
        filtrados = [
            it for it in itens
            if cnpj_orgao in str(it.get("orgao_cnpj", "")) or cnpj_orgao in str(it.get("numero_controle_pncp", ""))
        ]
        return (filtrados if filtrados else itens), ""
    except Exception as e:
        return [], str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_emendas_pix_transferegov(municipio: str = "SANTA MARIA DO HERVAL", uf: str = "RS"):
    url = "https://api.transferegov.gestao.gov.br/transferenciasespeciais/plano_acao_especial"
    params = {"uf_beneficiario_plano_acao": f"eq.{uf}", "nome_beneficiario_plano_acao": f"ilike.*{municipio}*"}
    try:
        resp = requests.get(url, params=params, headers=HEADERS_APP, timeout=30)
        if resp.status_code != 200:
            return pd.DataFrame(), url, f"Transferegov retornou HTTP {resp.status_code}"
        dados = resp.json()
        return (pd.DataFrame(dados) if dados else pd.DataFrame()), url, ""
    except Exception as e:
        return pd.DataFrame(), url, str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_emendas_cgu(ano: int, nome_autor: str, token_cgu: str):
    if not token_cgu:
        return pd.DataFrame(), "Token da CGU não informado."
    headers = {"Accept": "application/json", "chave-api-dados": token_cgu, "User-Agent": HEADERS_APP["User-Agent"]}
    todos = []
    for pagina in range(1, 6):
        params = {"ano": int(ano), "pagina": pagina}
        if nome_autor.strip():
            params["nomeAutor"] = nome_autor.strip()
        try:
            resp = requests.get("https://api.portaldatransparencia.gov.br/api-de-dados/emendas", headers=headers, params=params, timeout=20)
            if resp.status_code in (401, 403):
                return pd.DataFrame(), f"CGU retornou HTTP {resp.status_code}"
            if resp.status_code != 200:
                return pd.DataFrame(), f"CGU retornou HTTP {resp.status_code}"
            dados = resp.json()
            if not dados:
                break
            todos.extend(dados)
            if len(dados) < 15:
                break
        except Exception as e:
            return pd.DataFrame(), str(e)
    return pd.DataFrame(todos), ""


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_convenios_cgu(codigo_ibge: str, data_ini_br: str, data_fim_br: str, token_cgu: str):
    if not token_cgu:
        return pd.DataFrame(), "Token não informado."
    headers = {"Accept": "application/json", "chave-api-dados": token_cgu, "User-Agent": HEADERS_APP["User-Agent"]}
    todos = []
    for pagina in range(1, 6):
        try:
            resp = requests.get(
                "https://api.portaldatransparencia.gov.br/api-de-dados/convenios",
                headers=headers,
                params={"codigoIBGE": codigo_ibge, "dataInicial": data_ini_br, "dataFinal": data_fim_br, "pagina": pagina},
                timeout=20,
            )
            if resp.status_code in (401, 403):
                return pd.DataFrame(), f"CGU retornou HTTP {resp.status_code}"
            if resp.status_code != 200:
                return pd.DataFrame(), f"CGU retornou HTTP {resp.status_code}"
            dados = resp.json()
            if not dados:
                break
            todos.extend(dados)
            if len(dados) < 15:
                break
        except Exception as e:
            return pd.DataFrame(), str(e)
    return pd.DataFrame(todos), ""


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_multi24_receitas(exercicio: int):
    url = f"{MULTI24_BASE}/transparencia/dados-abertos/receita/index"
    payload = {"exercicio": int(exercicio), "codigo": None, "complemento_stn": None, "recurso_stn": None}
    try:
        resp = requests.post(url, json=payload, headers={"Content-Type": "application/json", "User-Agent": HEADERS_APP["User-Agent"]}, timeout=30)
        if resp.status_code != 200:
            return pd.DataFrame(), f"Prefeitura Multi24 retornou HTTP {resp.status_code}"
        resp.encoding = resp.apparent_encoding or "utf-8"
        raiz = ET.fromstring(resp.text.strip())
        linhas = []
        for item in raiz.findall(".//receita"):
            if item.find("descricao") is None and item.find("arrecadacao") is None:
                continue
            linhas.append({f.tag: (f.text or "").strip() for f in item if f.tag != "meses"})
        df = pd.DataFrame(linhas)
        for col in ["previsao_inicial", "previsao_adicional", "previsao_anulada", "arrecadacao", "deducao", "restituicao"]:
            if col in df.columns:
                df[col] = df[col].apply(converter_numero)
        return df, ""
    except Exception as e:
        return pd.DataFrame(), str(e)


@st.cache_data(ttl=3600, show_spinner=False)
def buscar_multi24_razao(exercicio: int, limit: int = 1000, offset: int = 0):
    url = f"{MULTI24_BASE}/transparencia/dados-abertos/razao/razao_receita_despesa"
    payload = {"exercicio": int(exercicio), "classificacao_inicial": None, "classificacao_final": None, "limit": int(limit), "offset": int(offset)}
    try:
        resp = requests.post(url, json=payload, headers={"Content-Type": "application/json", "User-Agent": HEADERS_APP["User-Agent"]}, timeout=45)
        if resp.status_code != 200:
            return pd.DataFrame(), f"Prefeitura Multi24 retornou HTTP {resp.status_code}"
        resp.encoding = resp.apparent_encoding or "utf-8"
        raiz = ET.fromstring(resp.text.strip())
        df = pd.DataFrame([{f.tag: (f.text or "").strip() for f in lanc} for lanc in raiz.findall(".//lancamento")])
        if "valor" in df.columns:
            df["valor"] = df["valor"].apply(converter_numero)
        return df, ""
    except Exception as e:
        return pd.DataFrame(), str(e)


@st.cache_data(ttl=86400, show_spinner=False)
def consultar_sancoes_cgu(cnpj_ou_cpf: str, token_cgu: str):
    doc = normalizar_documento(cnpj_ou_cpf)
    if not token_cgu or len(doc) < 11:
        return []
    headers = {"Accept": "application/json", "chave-api-dados": token_cgu, "User-Agent": HEADERS_APP["User-Agent"]}
    achados = []
    for cadastro in ("ceis", "cnep"):
        try:
            resp = requests.get(
                f"https://api.portaldatransparencia.gov.br/api-de-dados/{cadastro}",
                headers=headers,
                params={"codigoSancionado": doc, "pagina": 1},
                timeout=15,
            )
            if resp.status_code == 200:
                itens = resp.json()
                if isinstance(itens, list) and len(itens) > 0:
                    achados.append(f"{cadastro.upper()} ({len(itens)})")
        except Exception:
            pass
    return achados


# ==============================================================================
# MOTOR DE AUDITORIA, REDE SOCIETÁRIA & GERADOR LAI
# ==============================================================================
def detectar_conexoes_fornecedores(cache_rf: dict):
    por_endereco = defaultdict(list)
    por_socio = defaultdict(list)
    for cnpj, emp in cache_rf.items():
        if not emp:
            continue
        cep = limpar_digitos(emp.get("cep", ""))
        num = str(emp.get("numero", "")).strip().upper()
        if len(cep) == 8 and num and num not in ("SN", "S/N", "0"):
            por_endereco[f"{cep} nº {num}"].append((cnpj, emp.get("razao_social", cnpj)))
        for s in (emp.get("qsa") or []):
            nome_s = str(s.get("nome_socio", "")).strip().upper()
            if nome_s:
                por_socio[nome_s].append((cnpj, emp.get("razao_social", cnpj)))

    conexoes_cnpj = defaultdict(list)
    resumo_redes = []
    for end, lista in por_endereco.items():
        unicos = list({c: n for c, n in lista}.items())
        if len(unicos) >= 2:
            resumo_redes.append({"Tipo": "Mesmo Endereço", "Vínculo": end, "Empresas": " | ".join([f"{n} ({c})" for c, n in unicos])})
            for c, _ in unicos:
                conexoes_cnpj[c].append(f"Mesmo endereço ({end}) que outra fornecedora")
    for socio, lista in por_socio.items():
        unicos = list({c: n for c, n in lista}.items())
        if len(unicos) >= 2:
            resumo_redes.append({"Tipo": "Sócio em Comum", "Vínculo": socio, "Empresas": " | ".join([f"{n} ({c})" for c, n in unicos])})
            for c, _ in unicos:
                conexoes_cnpj[c].append(f"Sócio em comum ({socio}) com outra fornecedora")
    return conexoes_cnpj, pd.DataFrame(resumo_redes)


def avaliar_riscos_credor(valor_total: float, qtd_empenhos: int, dados_cnpj: dict, sancoes: list, conexoes: list, ano_ref: int):
    alertas = []
    nivel = 0
    if sancoes:
        alertas.append(f"🚨 LISTA SUJA FEDERAL: {', '.join(sancoes)}")
        nivel = 2
    if dados_cnpj:
        situacao = str(dados_cnpj.get("descricao_situacao_cadastral", "")).upper()
        dt_sit = dados_cnpj.get("data_situacao_cadastral", "")
        if situacao and situacao != "ATIVA":
            extra_dt = f" desde {dt_sit}" if dt_sit else ""
            alertas.append(f"🔴 Empresa NÃO ATIVA na Receita ({situacao}{extra_dt})")
            nivel = 2
        capital = converter_numero(dados_cnpj.get("capital_social"))
        if valor_total >= 50000 and capital > 0 and capital < (valor_total * 0.10):
            alertas.append(f"🟠 Capital social ({formatar_reais(capital)}) < 10% do total recebido no ano")
            nivel = max(nivel, 1)
        abertura = dados_cnpj.get("data_inicio_atividade")
        if abertura:
            try:
                dt_ab = pd.to_datetime(abertura).date()
                if dt_ab.year >= (ano_ref - 1):
                    alertas.append(f"🟠 Empresa recente (aberta em {dt_ab.strftime('%d/%m/%Y')})")
                    nivel = max(nivel, 1)
            except Exception:
                pass
    if qtd_empenhos >= 12 and valor_total >= 50000:
        alertas.append(f"🟠 Alta frequência: {qtd_empenhos} empenhos no ano (conferir possível fracionamento)")
        nivel = max(nivel, 1)
    for cx in conexoes:
        alertas.append(f"🟠 Rede societária: {cx}")
        nivel = max(nivel, 1)
    if not alertas:
        alertas.append("🟢 Sem alertas automáticos")
    return alertas, nivel


def gerar_rascunho_lai(orgao_nome: str, ano_ref: int, nome_credor: str, doc: str, alertas_txt: str, df_limpo: pd.DataFrame, total_emp: float, total_pag: float, col_nr: str, col_dt: str):
    exemplos = []
    for _, r in df_limpo.head(10).iterrows():
        nr = r[col_nr] if col_nr and col_nr in df_limpo.columns else "s/n"
        dt = r[col_dt] if col_dt and col_dt in df_limpo.columns else "s/data"
        exemplos.append(f"Empenho {nr} ({dt})")
    lista_str = ", ".join(exemplos) + (" (entre outros)" if len(df_limpo) > 10 else "")
    return f"""AO SETOR DE TRANSPARÊNCIA / e-SIC — {orgao_nome.upper()}
Assunto: Pedido de Acesso à Informação (Lei nº 12.527/2011 - LAI) — Fiscalização de Despesas ({ano_ref})

Prezados(as),

Com fundamento na Lei Federal nº 12.527/2011 (Lei de Acesso à Informação), solicito esclarecimentos e cópia digital dos documentos comprobatórios referentes às contratações/pagamentos efetuados ao fornecedor abaixo no exercício de {ano_ref}:

- Fornecedor: {nome_credor}
- CNPJ: {doc}
- Quantidade de empenhos localizados: {len(df_limpo)} (Total reservado/empenhado: {formatar_reais(total_emp)} | Total pago: {formatar_reais(total_pag)})
- Exemplos de empenhos: {lista_str}
- Pontos que motivam o pedido de verificação: {alertas_txt}

Solicita-se:
1) Cópia integral do processo licitatório, dispensa ou inexigibilidade que fundamentou os referidos empenhos;
2) Notas fiscais, ordens de fornecimento e atestes de recebimento dos serviços/produtos;
3) Esclarecimento formal sobre os apontamentos acima e justificativa para a não realização de licitação consolidada (se aplicável).

Atenciosamente,
[Seu Nome / Cidadão ou Vereador] — Santa Maria do Herval/RS"""


def exibir_dossie_empresa(doc: str, nome_credor: str, df_calc: pd.DataFrame, emp_rf: dict, alertas_txt: str, orgao_nome: str, ano_ref: int, key_prefix: str):
    df_emp_empresa = df_calc[df_calc["_DOC"] == doc].copy()
    col_dt = encontrar_coluna(df_emp_empresa, ["DT_EMPENHO", "DATA_EMPENHO", "DT_LANCAMENTO", "DATA", "DT_MOVIMENTO"])
    col_nr = encontrar_coluna(df_emp_empresa, ["NR_EMPENHO", "NUM_EMPENHO", "NUMERO_EMPENHO", "CD_EMPENHO"])
    col_mod = encontrar_coluna(df_emp_empresa, ["MODALIDADE_LICITACAO", "DS_MODALIDADE", "CD_MODALIDADE", "TP_LICITACAO", "NR_LICITACAO"])
    col_ve = encontrar_coluna(df_emp_empresa, ["VL_EMPENHO", "VL_EMPENHADO", "VALOR_EMPENHO"])
    col_vl = encontrar_coluna(df_emp_empresa, ["VL_LIQUIDACAO", "VL_LIQUIDADO"])
    col_vp = encontrar_coluna(df_emp_empresa, ["VL_PAGAMENTO", "VL_PAGO"])
    col_hist = encontrar_coluna(df_emp_empresa, ["HISTORICO", "DS_HISTORICO", "DESCRICAO", "OBS"])

    if col_dt:
        df_emp_empresa["_DT_ORD"] = pd.to_datetime(df_emp_empresa[col_dt], dayfirst=True, errors="coerce")
        df_emp_empresa = df_emp_empresa.sort_values("_DT_ORD", ascending=True).drop(columns=["_DT_ORD"])

    df_limpo = df_emp_empresa.drop(columns=["_VAL", "_PAG", "_DOC", "_NOM", "_HIST"], errors="ignore")
    prioritarias = [c for c in [col_dt, col_nr, col_ve, col_vl, col_vp, col_mod, col_hist] if c and c in df_limpo.columns]
    restantes = [c for c in df_limpo.columns if c not in prioritarias]
    df_limpo = df_limpo[prioritarias + restantes]

    total_emp = df_emp_empresa["_VAL"].sum()
    total_pag = df_emp_empresa["_PAG"].sum()

    c_info1, c_info2 = st.columns(2)
    with c_info1:
        st.markdown(f"**CNPJ:** `{doc}` | **Alertas:** {alertas_txt}")
        if emp_rf:
            sit = emp_rf.get("descricao_situacao_cadastral", "N/D")
            dt_sit = emp_rf.get("data_situacao_cadastral", "N/D")
            motivo = emp_rf.get("descricao_motivo_situacao_cadastral", "")
            end_busca = f"{emp_rf.get('logradouro', '')}, {emp_rf.get('numero', '')}, {emp_rf.get('municipio', '')} - {emp_rf.get('uf', '')}, {emp_rf.get('cep', '')}"
            maps_url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(end_busca)}"
            st.markdown(f"**Situação Receita Federal:** `{sit}` (desde `{dt_sit}`) {f'— {motivo}' if motivo else ''}")
            st.markdown(f"**Abertura:** `{emp_rf.get('data_inicio_atividade', 'N/D')}` | **Capital:** {formatar_reais(converter_numero(emp_rf.get('capital_social')))}")
            st.markdown(f"**Ramo (CNAE):** {emp_rf.get('cnae_fiscal_descricao', 'N/D')}")
            st.markdown(f"**Endereço:** {end_busca}")
            st.markdown(f"📍 [Ver fachada/endereço no Google Maps]({maps_url}) | 🔗 [Comprovante Oficial Receita Federal](https://solucoes.receita.fazenda.gov.br/Servicos/cnpjreva/cnpjreva_solicitacao.asp)")
            socios = [s.get("nome_socio", "") for s in (emp_rf.get("qsa") or []) if s.get("nome_socio")]
            if socios:
                st.markdown(f"**Sócios/Administradores:** {', '.join(socios)}")
    with c_info2:
        st.metric("Quantidade de Empenhos no Ano", len(df_emp_empresa))
        st.metric("Dinheiro Reservado (Empenhado)", formatar_reais(total_emp))
        st.metric("Dinheiro que Saiu da Conta (Pago)", formatar_reais(total_pag))

    st.markdown(f"#### 📋 Lista Completa dos {len(df_limpo)} Empenho(s):")
    st.dataframe(df_limpo, use_container_width=True)

    csv_det = df_limpo.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig")
    st.download_button(f"📥 Baixar os {len(df_limpo)} empenhos (Excel / CSV)", data=csv_det, file_name=f"empenhos_{doc}.csv", mime="text/csv", key=f"dl_{key_prefix}_{doc}")

    with st.expander("📝 Gerar Pedido de Informação Formal (LAI / Requerimento de Vereador)"):
        rascunho = gerar_rascunho_lai(orgao_nome, ano_ref, nome_credor, doc, alertas_txt, df_limpo, total_emp, total_pag, col_nr, col_dt)
        st.text_area("Copie o texto abaixo:", value=rascunho, height=290, key=f"lai_{key_prefix}_{doc}")


def executar_auditoria_empenhos(df_emp: pd.DataFrame, url_fonte: str, ano_usado: int, qtd_top_auditar: int, token_cgu: str):
    col_doc = encontrar_coluna(df_emp, ["Cnpj_Cpf", "CNPJ_CPF", "CGC_CPF_CREDOR", "NR_CPF_CNPJ_CREDOR", "CPF_CNPJ_CREDOR", "NR_DOCUMENTO"])
    col_nom = encontrar_coluna(df_emp, ["Nm_Credor", "NM_CREDOR", "NO_CREDOR", "CREDOR"])
    col_val = encontrar_coluna(df_emp, ["Vl_Empenho", "VL_EMPENHO", "VL_EMPENHADO", "Vl_Pagamento", "VL_PAGAMENTO", "VL_PAGO"])
    col_pag = encontrar_coluna(df_emp, ["Vl_Pagamento", "VL_PAGAMENTO", "VL_PAGO"])
    col_hist = encontrar_coluna(df_emp, ["Historico", "HISTORICO", "DS_HISTORICO", "DESCRICAO"])

    df_calc = df_emp.copy()
    df_calc["_VAL"] = df_calc[col_val].apply(converter_numero) if col_val else 0.0
    df_calc["_PAG"] = df_calc[col_pag].apply(converter_numero) if col_pag else 0.0
    df_calc["_DOC"] = df_calc[col_doc].apply(normalizar_documento) if col_doc else ""
    df_calc["_NOM"] = df_calc[col_nom].astype(str) if col_nom else "N/D"
    df_calc["_HIST"] = df_calc[col_hist].astype(str) if col_hist else ""

    credores = (
        df_calc[df_calc["_DOC"].str.len() == 14]
        .groupby("_DOC", as_index=False)
        .agg(Credor=("_NOM", "first"), Qtd_Empenhos=("_VAL", "count"), Total_Empenhado=("_VAL", "sum"), Total_Pago=("_PAG", "sum"))
        .sort_values("Total_Empenhado", ascending=False)
    )

    top_credores = credores.head(qtd_top_auditar).copy()
    cache_rf = {}
    cache_sanc = {}
    barra = st.progress(0, text="Consultando Receita Federal (BrasilAPI/MinhaReceita/CNPJ.ws) e CGU...")

    for idx, (_, row) in enumerate(top_credores.iterrows()):
        doc = row["_DOC"]
        cache_rf[doc] = consultar_cnpj_brasilapi(doc)
        time.sleep(0.25)
        cache_sanc[doc] = consultar_sancoes_cgu(doc, token_cgu) if token_cgu else []
        if token_cgu:
            time.sleep(0.35)
        barra.progress((idx + 1) / max(len(top_credores), 1))
    barra.empty()

    conexoes_cnpj, df_redes = detectar_conexoes_fornecedores(cache_rf)

    resultados_cruz = []
    for _, row in top_credores.iterrows():
        doc = row["_DOC"]
        emp_rf = cache_rf.get(doc)
        sanc = cache_sanc.get(doc, [])
        conx = conexoes_cnpj.get(doc, [])
        alertas, nivel = avaliar_riscos_credor(row["Total_Empenhado"], row["Qtd_Empenhos"], emp_rf, sanc, conx, ano_usado)
        resultados_cruz.append({
            "Nivel": nivel,
            "Alertas": " | ".join(alertas),
            "Credor": row["Credor"],
            "CNPJ": doc,
            "Qtd Empenhos": int(row["Qtd_Empenhos"]),
            "Reservado (Empenhado)": row["Total_Empenhado"],
            "Saiu da Conta (Pago)": row["Total_Pago"],
            "Ramo (CNAE)": (emp_rf or {}).get("cnae_fiscal_descricao", "N/D"),
            "Abertura": (emp_rf or {}).get("data_inicio_atividade", "N/D"),
            "Capital Social": converter_numero((emp_rf or {}).get("capital_social")) if emp_rf else None,
            "Situacao RF": (emp_rf or {}).get("descricao_situacao_cadastral", "N/D"),
            "Data Situacao RF": (emp_rf or {}).get("data_situacao_cadastral", "N/D"),
        })

    st.session_state["emp_df"] = df_emp
    st.session_state["emp_url"] = url_fonte
    st.session_state["emp_ano"] = ano_usado
    st.session_state["df_cruz"] = pd.DataFrame(resultados_cruz)
    st.session_state["df_redes"] = df_redes
    st.session_state["cache_rf"] = cache_rf
    st.session_state["todos_credores"] = credores

    resumo_temas = []
    for nome_tema, termos in PALAVRAS_SENSIVEIS:
        sub = df_calc[df_calc["_HIST"].str.upper().str.contains("|".join(termos), na=False)]
        resumo_temas.append({
            "Tema de Fiscalização": nome_tema,
            "Ocorrências": len(sub),
            "Reservado (Empenhado)": sub["_VAL"].sum(),
            "Saiu da Conta (Pago)": sub["_PAG"].sum(),
        })
    st.session_state["df_temas"] = pd.DataFrame(resumo_temas)
    st.session_state["df_calc_emp"] = df_calc


# ==============================================================================
# INTERFACE PRINCIPAL
# ==============================================================================
st.title("🛡️ Fiscaliza Herval V6.4 — Controle Social Completo")
st.markdown(
    """
    Painel de fiscalização de **Santa Maria do Herval/RS**: cruza **Gastos (TCE-RS)**, **Saúde Fiscal/LRF (SICONFI)**, **Emendas Federais, Estaduais & PIX**, **Licitações (PNCP)**, **Eleições (TSE)**, **Portal da Prefeitura (Multi24)**, **Receita Federal** e **Lista Suja (CGU)**.
    > **Princípio de Auditoria:** Os alertas apontam *indícios que merecem conferência documental e pedido de esclarecimento*, nunca sentença prévia.
    """
)

with st.sidebar:
    st.header("⚙️ Filtros Gerais")
    orgao_nome = st.selectbox("Órgão Municipal", list(ORGAOS.keys()))
    orgao_info = ORGAOS[orgao_nome]

    hoje = date.today()
    ano_ref = st.selectbox("Ano do Raio-X (Empenhos / SICONFI / TCE-RS)", [hoje.year, hoje.year - 1, hoje.year - 2, 2023])
    data_ini = st.date_input("Data inicial (Convênios / Diários)", value=date(hoje.year, 1, 1))
    data_fim = st.date_input("Data final (Convênios / Diários)", value=hoje)

    st.divider()
    st.subheader("🔑 Portal da Transparência (CGU)")
    chave_servidor = obter_chave_cgu_salva()
    if chave_servidor:
        token_cgu = chave_servidor
        st.success("🔐 Chave CGU protegida no servidor!")
    else:
        token_cgu = st.text_input("Token da API (uso local)", value="", type="password").strip()
        if token_cgu:
            st.success("Chave CGU ativa nesta sessão!")
        else:
            st.warning("Sem chave CGU (CEIS/CNEP/Convênios desativados).")

    st.divider()
    st.caption(f"**IBGE:** {IBGE_SMH} | **TSE:** {TSE_SMH} | **TCE-RS:** {orgao_info['tce_rs']}")

aba1, aba2, aba3, aba4, aba5, aba6, aba7 = st.tabs([
    "🚨 Central de Alertas",
    "🌡️ Termômetro Fiscal",
    "💰 Emendas (Fed & Est) & PIX",
    "📢 Licitações & Contratos",
    "🏗️ Obras Públicas",
    "🗳️ Eleições & Doadores",
    "📰 Diários & Prefeitura",
])

# ------------------------------------------------------------------------------
# ABA 1: CENTRAL DE ALERTAS
# ------------------------------------------------------------------------------
with aba1:
    st.subheader(f"Radar de Auditoria Automática — {orgao_nome} ({ano_ref})")
    st.info(
        "**Dicionário rápido:**  "
        "**Empenhado** = Dinheiro reservado | "
        "**Liquidado** = Serviço/produto entregue | "
        "**Pago** = Dinheiro que saiu da conta."
    )

    qtd_top_auditar = st.slider("Quantas empresas maiores recebedoras auditar na Receita Federal e CGU?", 10, 40, 20)

    if st.button(f"🚨 Rodar Raio-X Completo ({ano_ref})", type="primary"):
        with st.spinner(f"Buscando empenhos de {ano_ref} no TCE-RS..."):
            df_emp, url_emp, err_emp = buscar_empenhos_tcers(ano_ref, orgao_info["tce_rs"])

        if err_emp or df_emp.empty:
            st.warning(
                f"O servidor do TCE-RS bloqueou a coleta automática vinda da nuvem (`{err_emp}`). "
                f"**Resolva em 10 segundos usando o Passo 1 e 2 logo abaixo!**"
            )
        else:
            executar_auditoria_empenhos(df_emp, url_emp, ano_ref, qtd_top_auditar, token_cgu)

    url_direta_emp = f"https://dados.tce.rs.gov.br/dados/municipal/empenhos/{ano_ref}/{orgao_info['tce_rs']}.csv.zip"
    with st.expander("📤 Modo Nuvem / Contingência TCE-RS (se der HTTP 403 na nuvem, use aqui!)", expanded=("df_cruz" not in st.session_state)):
        st.markdown(
            f"**1.** Clique para baixar o arquivo oficial direto no seu navegador (no Brasil não bloqueia):  \n"
            f"👉 **[Baixar Empenhos {ano_ref} — {orgao_nome} ({orgao_info['tce_rs']}.csv.zip)]({url_direta_emp})**  \n"
            f"**2.** Solte o arquivo `.zip` (ou `.csv`) baixado na caixa abaixo:"
        )
        arq_emp_up = st.file_uploader("Enviar arquivo de Empenhos do TCE-RS (.zip ou .csv)", type=["zip", "csv"], key="up_emp_tcers")
        if arq_emp_up is not None and st.button("🚨 Auditar Arquivo Enviado Agora", type="primary"):
            df_up = ler_arquivo_tcers_enviado(arq_emp_up)
            if df_up.empty:
                st.error("Não foi possível ler este arquivo. Confira se é o arquivo de Empenhos do TCE-RS.")
            else:
                executar_auditoria_empenhos(df_up, f"Arquivo enviado ({arq_emp_up.name})", ano_ref, qtd_top_auditar, token_cgu)

    if "df_cruz" in st.session_state:
        df_cruz = st.session_state["df_cruz"]
        df_redes = st.session_state.get("df_redes", pd.DataFrame())
        df_temas = st.session_state["df_temas"]
        df_calc = st.session_state["df_calc_emp"]
        cache_rf = st.session_state.get("cache_rf", {})
        todos_credores = st.session_state.get("todos_credores", pd.DataFrame())
        url_emp = st.session_state["emp_url"]
        ano_usado = st.session_state["emp_ano"]

        criticos = df_cruz[df_cruz["Nivel"] == 2]
        atencao = df_cruz[df_cruz["Nivel"] == 1]

        st.success(
            f"🗣️ **Resumo em Linguagem Simples ({ano_usado}):** "
            f"Foram analisados **{len(df_calc)}** lançamentos de gastos, somando **{formatar_reais(df_calc['_VAL'].sum())}** reservados (empenhados) "
            f"e **{formatar_reais(df_calc['_PAG'].sum())}** efetivamente pagos. "
            f"Entre as {len(df_cruz)} maiores empresas auditadas, **{len(criticos)}** apresentaram alerta crítico "
            f"e **{len(atencao)}** apresentaram ponto de atenção."
        )
        st.caption(f"Fonte dos dados: {url_emp}")

        if not df_redes.empty:
            st.warning("🕸️ **Conexões Detectadas entre Fornecedores (Mesmo Endereço ou Sócio em Comum):**")
            st.dataframe(df_redes, use_container_width=True)

        if not criticos.empty:
            st.error(f"🚨 **ALERTA CRÍTICO ({len(criticos)} empresa(s)):** Constam na Lista Suja Federal ou com situação NÃO ATIVA na Receita Federal.")
            st.dataframe(criticos.drop(columns=["Nivel"]), use_container_width=True)

        if not atencao.empty:
            st.warning(f"🟠 **PONTOS DE ATENÇÃO ({len(atencao)} empresa(s)):** Capital baixo, abertura recente, alta frequência de empenhos ou conexão societária.")
            st.dataframe(atencao.drop(columns=["Nivel"]), use_container_width=True)

        st.divider()
        st.markdown("## 📂 Inspecionar Empenhos, Mapa e Gerar Pedido de Informação (LAI)")
        alertadas = df_cruz[df_cruz["Nivel"] >= 1].sort_values(["Nivel", "Reservado (Empenhado)"], ascending=[False, False])
        if alertadas.empty:
            st.info("Nenhuma empresa com alerta no recorte atual.")
        else:
            for idx_al, (_, row_al) in enumerate(alertadas.iterrows()):
                icone = "🚨" if row_al["Nivel"] == 2 else "🟠"
                titulo_btn = f"{icone} {row_al['Credor']} | {row_al['Qtd Empenhos']} empenhos | {formatar_reais(row_al['Reservado (Empenhado)'])} — Abrir Dossiê e Gerar Ofício"
                with st.expander(titulo_btn):
                    exibir_dossie_empresa(
                        doc=row_al["CNPJ"], nome_credor=row_al["Credor"], df_calc=df_calc,
                        emp_rf=cache_rf.get(row_al["CNPJ"]), alertas_txt=row_al["Alertas"],
                        orgao_nome=orgao_nome, ano_ref=ano_usado, key_prefix=f"al_{idx_al}",
                    )

        if not todos_credores.empty:
            with st.expander("🔎 Inspecionar QUALQUER outra empresa do ano (mesmo sem alerta)"):
                opcoes_emp = {
                    f"{r['Credor']} (CNPJ {r['_DOC']} — {int(r['Qtd_Empenhos'])} empenhos | {formatar_reais(r['Total_Empenhado'])})": r["_DOC"]
                    for _, r in todos_credores.iterrows()
                }
                escolha_label = st.selectbox("Escolha a empresa:", list(opcoes_emp.keys()))
                doc_sel = opcoes_emp[escolha_label]
                if st.button("📋 Abrir Dossiê Completo desta Empresa"):
                    emp_rf_livre = cache_rf.get(doc_sel) or consultar_cnpj_brasilapi(doc_sel)
                    nome_livre = todos_credores.loc[todos_credores["_DOC"] == doc_sel, "Credor"].iloc[0]
                    exibir_dossie_empresa(
                        doc=doc_sel, nome_credor=nome_livre, df_calc=df_calc,
                        emp_rf=emp_rf_livre, alertas_txt="Inspeção manual",
                        orgao_nome=orgao_nome, ano_ref=ano_usado, key_prefix="livre",
                    )

        st.divider()
        c_esq, c_dir = st.columns(2)
        with c_esq:
            st.markdown("### 🔎 Radar de Gastos Sensíveis")
            st.dataframe(df_temas, use_container_width=True, column_config={"Reservado (Empenhado)": st.column_config.NumberColumn(format="R$ %.2f"), "Saiu da Conta (Pago)": st.column_config.NumberColumn(format="R$ %.2f")})
            tema_ver = st.selectbox("Ver empenhos do tema:", [t[0] for t in PALAVRAS_SENSIVEIS])
            termos_sel = dict(PALAVRAS_SENSIVEIS)[tema_ver]
            df_tema_det = df_calc[df_calc["_HIST"].str.upper().str.contains("|".join(termos_sel), na=False)]
            st.caption(f"{len(df_tema_det)} empenhos encontrados para '{tema_ver}'.")
            st.dataframe(df_tema_det.drop(columns=["_VAL", "_PAG", "_DOC", "_NOM", "_HIST"]).head(100), use_container_width=True)

        with c_dir:
            st.markdown("### 🏆 Ranking: Maiores Recebedores")
            st.dataframe(df_cruz.drop(columns=["Nivel"]), use_container_width=True, column_config={"Reservado (Empenhado)": st.column_config.NumberColumn(format="R$ %.2f"), "Saiu da Conta (Pago)": st.column_config.NumberColumn(format="R$ %.2f"), "Capital Social": st.column_config.NumberColumn(format="R$ %.2f")})
            csv_cruz = df_cruz.drop(columns=["Nivel"]).to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig")
            st.download_button("📥 Baixar Relatório Completo (Excel / CSV)", csv_cruz, f"alertas_smh_{ano_usado}.csv", "text/csv")

# ------------------------------------------------------------------------------
# ABA 2: TERMÔMETRO FISCAL
# ------------------------------------------------------------------------------
with aba2:
    st.subheader(f"🌡️ Termômetro Fiscal da Cidade — Santa Maria do Herval ({ano_ref})")
    st.markdown(
        "Consulta direto no **SICONFI (Tesouro Nacional)** os relatórios entregues pelo município (**RREO / RREO Simplificado** e **RGF / RGF Simplificado**) "
        "para conferir **25% Educação**, **15% Saúde** e **Folha de Pagamento (54% Prefeitura / 6% Câmara)**."
    )

    ano_siconfi = st.selectbox("Escolha o ano para o Termômetro Fiscal:", [2025, 2024, 2023, 2026], index=0, key="sel_ano_siconfi")

    if st.button("🌡️ Calcular Termômetro Fiscal (SICONFI)", type="primary"):
        with st.spinner(f"Consultando relatórios oficiais de {ano_siconfi} no Tesouro Nacional (SICONFI)..."):
            df_rreo, per_rreo, tipo_rreo, err_rreo = buscar_rreo_completo_siconfi(IBGE_SMH, ano_siconfi)
            df_rgf_e, p_tipo_e, p_num_e, tipo_rgf_e, err_rgf_e = buscar_rgf_siconfi(IBGE_SMH, ano_siconfi, "E")
            df_rgf_l, p_tipo_l, p_num_l, tipo_rgf_l, err_rgf_l = buscar_rgf_siconfi(IBGE_SMH, ano_siconfi, "L")

        if err_rreo and err_rgf_e:
            st.error(f"SICONFI não retornou dados para {ano_siconfi}: {err_rreo}.")
        else:
            ind = extrair_indicadores_siconfi(df_rreo, df_rgf_e)
            ind_leg = extrair_indicadores_siconfi(pd.DataFrame(), df_rgf_l)
            st.session_state["siconfi_ind"] = ind
            st.session_state["siconfi_leg"] = ind_leg
            st.session_state["siconfi_meta"] = {
                "ano": ano_siconfi, "per_rreo": per_rreo, "tipo_rreo": tipo_rreo,
                "rgf_e": f"{p_num_e}º {'Semestre' if p_tipo_e == 'S' else 'Quadrimestre'} ({tipo_rgf_e})",
                "rgf_l": f"{p_num_l}º {'Semestre' if p_tipo_l == 'S' else 'Quadrimestre'} ({tipo_rgf_l})",
            }

    if "siconfi_ind" in st.session_state:
        ind = st.session_state["siconfi_ind"]
        ind_leg = st.session_state["siconfi_leg"]
        meta = st.session_state["siconfi_meta"]

        if meta["per_rreo"] and meta["per_rreo"] < 6:
            st.info(f"📅 **Relatório oficial:** `{meta['tipo_rreo']}` — **{meta['per_rreo']}º Bimestre de {meta['ano']}**.")
        elif meta["per_rreo"] == 6:
            st.success(f"📅 **Relatório oficial:** `{meta['tipo_rreo']}` — **Exercício FECHADO (6º Bimestre de {meta['ano']})**.")

        c1, c2, c3, c4 = st.columns(4)
        with c1:
            ed = ind["pct_educacao"]
            if ed is None: st.metric("📚 Educação (Mín. 25%)", "Ver tabela")
            elif ed >= 25.0: st.metric("📚 Educação (Mín. 25%)", f"{ed:.2f}%", "🟢 Dentro do mínimo")
            else: st.metric("📚 Educação (Mín. 25%)", f"{ed:.2f}%", "🔴 Abaixo de 25%", delta_color="inverse")
        with c2:
            sa = ind["pct_saude"]
            if sa is None: st.metric("🏥 Saúde (Mín. 15%)", "Ver tabela")
            elif sa >= 15.0: st.metric("🏥 Saúde (Mín. 15%)", f"{sa:.2f}%", "🟢 Dentro do mínimo")
            else: st.metric("🏥 Saúde (Mín. 15%)", f"{sa:.2f}%", "🔴 Abaixo de 15%", delta_color="inverse")
        with c3:
            pe = ind["pct_pessoal"]
            if pe is None: st.metric("👥 Folha Prefeitura (Máx. 54%)", "N/D")
            elif pe >= 54.0: st.metric("👥 Folha Prefeitura (Máx. 54%)", f"{pe:.2f}%", "🔴 Estourou teto LRF", delta_color="inverse")
            elif pe >= 51.3: st.metric("👥 Folha Prefeitura (Máx. 54%)", f"{pe:.2f}%", "🟠 Prudencial (51,3%)", delta_color="inverse")
            elif pe >= 48.6: st.metric("👥 Folha Prefeitura (Máx. 54%)", f"{pe:.2f}%", "🟡 Alerta LRF (48,6%)", delta_color="inverse")
            else: st.metric("👥 Folha Prefeitura (Máx. 54%)", f"{pe:.2f}%", "🟢 Regular (< 48,6%)")
        with c4:
            pl = ind_leg["pct_pessoal"]
            if pl is None: st.metric("🏛️ Folha Câmara (Máx. 6%)", "N/D")
            elif pl >= 6.0: st.metric("🏛️ Folha Câmara (Máx. 6%)", f"{pl:.2f}%", "🔴 Estourou 6%", delta_color="inverse")
            elif pl >= 5.4: st.metric("🏛️ Folha Câmara (Máx. 6%)", f"{pl:.2f}%", "🟡 Perto do limite", delta_color="inverse")
            else: st.metric("🏛️ Folha Câmara (Máx. 6%)", f"{pl:.2f}%", "🟢 Regular (< 5,4%)")

        if ind["rcl_valor"]:
            st.caption(f"💵 **RCL (12 meses):** {formatar_reais(ind['rcl_valor'])} | **Folha Prefeitura ({meta['rgf_e']}):** {formatar_reais(ind['dtp_valor'])}")

        st.divider()
        st.markdown("### 🍰 Para onde foi o dinheiro? (Gastos por Área — RREO Anexo 02)")
        df_ar = ind["df_areas"]
        if not df_ar.empty:
            col_g1, col_g2 = st.columns([1.3, 1])
            with col_g1: st.bar_chart(df_ar.set_index("Área")["A cada R$ 100 gastos"])
            with col_g2: st.dataframe(df_ar, use_container_width=True, column_config={"Gasto Empenhado (R$)": st.column_config.NumberColumn(format="R$ %.2f")})

        with st.expander("📋 Conferir números detalhados oficiais (Anexos 08, 12, 14 e RGF Pessoal)"):
            if not ind["df_anexo08"].empty: st.dataframe(ind["df_anexo08"][["conta", "coluna", "valor"]].head(80), use_container_width=True)
            if not ind["df_anexo12"].empty: st.dataframe(ind["df_anexo12"][["conta", "coluna", "valor"]].head(80), use_container_width=True)
            if not ind["df_anexo14"].empty: st.dataframe(ind["df_anexo14"][["conta", "coluna", "valor"]].head(80), use_container_width=True)
            if not ind["df_rgf01"].empty: st.dataframe(ind["df_rgf01"][["conta", "coluna", "valor"]].head(40), use_container_width=True)

    st.divider()
    st.markdown("### ⚖️ Comparação Regional: Escolha os Municípios do Rio Grande do Sul")
    municipios_rs = buscar_municipios_rs_ibge()
    padrao_cidades = [c for c in ["Santa Maria do Herval", "Morro Reuter", "Picada Café", "Presidente Lucena"] if c in municipios_rs]
    cidades_escolhidas = st.multiselect("Municípios para comparar (máx. 8):", options=list(municipios_rs.keys()), default=padrao_cidades, max_selections=8)

    if st.button("⚖️ Comparar Municípios Selecionados agora"):
        if not cidades_escolhidas:
            st.warning("Selecione pelo menos 1 município.")
        else:
            linhas_comp = []
            barra_c = st.progress(0, text="Buscando dados no SICONFI...")
            for i, nome_cid in enumerate(cidades_escolhidas):
                ibge_cid = municipios_rs[nome_cid]
                df_rr_c, per_c, tipo_c, _ = buscar_rreo_completo_siconfi(ibge_cid, ano_siconfi)
                df_rg_c, _, _, _, _ = buscar_rgf_siconfi(ibge_cid, ano_siconfi, "E")
                ind_c = extrair_indicadores_siconfi(df_rr_c, df_rg_c)
                linhas_comp.append({
                    "Município": nome_cid,
                    "Relatório": f"{per_c}º Bim/{ano_siconfi} ({tipo_c})" if per_c else "N/D",
                    "Educação (%) [Mín 25%]": ind_c["pct_educacao"],
                    "Saúde (%) [Mín 15%]": ind_c["pct_saude"],
                    "Folha Prefeitura (%) [Máx 54%]": ind_c["pct_pessoal"],
                    "RCL 12 meses (R$)": ind_c["rcl_valor"],
                })
                barra_c.progress((i + 1) / len(cidades_escolhidas))
            barra_c.empty()
            df_comp = pd.DataFrame(linhas_comp)
            st.dataframe(df_comp, use_container_width=True, column_config={"Educação (%) [Mín 25%]": st.column_config.NumberColumn(format="%.2f%%"), "Saúde (%) [Mín 15%]": st.column_config.NumberColumn(format="%.2f%%"), "Folha Prefeitura (%) [Máx 54%]": st.column_config.NumberColumn(format="%.2f%%"), "RCL 12 meses (R$)": st.column_config.NumberColumn(format="R$ %.2f")})
            st.bar_chart(df_comp.set_index("Município")[["Educação (%) [Mín 25%]", "Saúde (%) [Mín 15%]", "Folha Prefeitura (%) [Máx 54%]"]])
            st.download_button("📥 Baixar Comparação (CSV)", df_comp.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), f"comparacao_regional_{ano_siconfi}.csv", "text/csv")

# ------------------------------------------------------------------------------
# ABA 3: EMENDAS (FEDERAIS, ESTADUAIS RS & PIX) + LISTA SUJA
# ------------------------------------------------------------------------------
with aba3:
    st.subheader("💰 Emendas Parlamentares (Federais & Estaduais RS), Emendas PIX e Convênios")

    # 1) EMENDAS PIX FEDERAIS
    st.markdown("### 1️⃣ Emendas PIX Federais — Transferências Especiais (Transferegov)")
    if st.button("🔎 Buscar Emendas PIX de Santa Maria do Herval", type="primary"):
        with st.spinner("Consultando Transferegov..."):
            df_pix, url_pix, err_pix = buscar_emendas_pix_transferegov("SANTA MARIA DO HERVAL", "RS")
        if err_pix: st.error(err_pix)
        elif df_pix.empty: st.info("Nenhuma Emenda PIX retornada.")
        else:
            st.session_state["df_pix"] = df_pix
            st.session_state["url_pix"] = url_pix

    if "df_pix" in st.session_state and not st.session_state["df_pix"].empty:
        df_pix = st.session_state["df_pix"]
        url_pix = st.session_state["url_pix"]
        st.markdown(f"🔗 **Fonte direta Transferegov:** [{url_pix}]({url_pix})")
        col_vp = encontrar_coluna(df_pix, ["valor_previsto_plano_acao", "valor_previsto", "vl_previsto"])
        col_vr = encontrar_coluna(df_pix, ["valor_repassado_plano_acao", "valor_repassado", "valor_liberado", "vl_repassado"])
        m1, m2, m3 = st.columns(3)
        m1.metric("Emendas PIX encontradas", len(df_pix))
        if col_vp: m2.metric("Valor Previsto Total", formatar_reais(df_pix[col_vp].apply(converter_numero).sum()))
        if col_vr: m3.metric("Valor Já Repassado", formatar_reais(df_pix[col_vr].apply(converter_numero).sum()))
        st.dataframe(df_pix, use_container_width=True)
        st.download_button("📥 Baixar Emendas PIX (CSV)", df_pix.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), "emendas_pix_smh.csv", "text/csv")

    st.divider()

    # 2) EMENDAS ESTADUAIS RS & CONVÊNIOS/PARCERIAS DO ESTADO (NOVO!)
    st.markdown("### 2️⃣ Emendas Parlamentares Estaduais (RS) & Repasses do Estado")
    st.caption(
        "Combina os dados abertos oficiais do **Estado do RS (`dados.rs.gov.br` — CAGE/SEFAZ)** "
        "com o **Painel de Emendas Estaduais (Power BI)** e a **Assembleia Legislativa (ALRS)**."
    )

    col_est1, col_est2 = st.columns(2)
    with col_est1:
        st.markdown("#### 🏛️ Convênios de Despesa & Parcerias do Estado (`dados.rs.gov.br`)")
        if st.button("🔎 Buscar Repasses/Convênios do Estado RS para SMH", type="primary"):
            with st.spinner("Consultando catálogo oficial CKAN do Estado do RS (dados.rs.gov.br)..."):
                recursos_rs, err_rs = buscar_recursos_convenios_dados_rs()
            if err_rs or not recursos_rs:
                st.warning(f"Não foi possível acessar a API do Dados RS automaticamente ({err_rs}). Use os links oficiais ao lado.")
            else:
                resultados_est = {}
                for rec in recursos_rs:
                    nome_r = rec.get("name", "Arquivo RS")
                    url_r = rec.get("url", "")
                    if url_r:
                        df_r_est, err_dl = baixar_e_filtrar_recurso_dados_rs(url_r, "SANTA MARIA DO HERVAL", ORGAOS["Prefeitura Municipal de Santa Maria do Herval"]["cnpj"])
                        resultados_est[nome_r] = (df_r_est, url_r, err_dl)
                st.session_state["res_dados_rs"] = resultados_est

        if "res_dados_rs" in st.session_state:
            for nome_r, (df_r_est, url_r, err_dl) in st.session_state["res_dados_rs"].items():
                st.markdown(f"**{nome_r}** — [Link direto do arquivo estadual]({url_r})")
                if err_dl:
                    st.warning(f"Aviso ao baixar '{nome_r}': {err_dl}")
                elif df_r_est.empty:
                    st.info(f"Nenhum registro com 'Santa Maria do Herval' encontrado em {nome_r}.")
                else:
                    st.success(f"{len(df_r_est)} registro(s) encontrado(s) para Santa Maria do Herval!")
                    st.dataframe(df_r_est, use_container_width=True)
                    st.download_button(
                        f"📥 Baixar {nome_r} (CSV)",
                        df_r_est.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"),
                        f"estado_rs_{limpar_digitos(nome_r)[:10] or 'dados'}_smh.csv",
                        "text/csv",
                        key=f"dl_rs_{nome_r}",
                    )

    with col_est2:
        st.markdown("#### 🗳️ Painel Oficial de Emendas dos Deputados Estaduais (CAGE/SPGG)")
        st.markdown(
            "Como o painel específico por **Deputado Estadual** fica dentro de um relatório Power BI do Governo do RS:  \n"
            "1. Abra o **[Painel de Emendas Estaduais — Transparência RS](https://www.transparencia.rs.gov.br/emendas-parlamentares/emendas-parlamentares-estaduais/dados/)** "
            "*(ou o **[Portal da ALRS](https://transparencia.al.rs.gov.br/)**)*.  \n"
            "2. Filtre por **Santa Maria do Herval** e clique em **Exportar dados (`.csv`)**.  \n"
            "3. Envie o `.csv` abaixo para resumirmos automaticamente por Deputado Estadual!"
        )
        arq_est_em = st.file_uploader("Enviar CSV exportado do Painel de Emendas Estaduais (RS):", type=["csv"], key="up_emendas_rs")
        if arq_est_em is not None:
            try:
                raw_est = arq_est_em.getvalue()
                df_em_est = pd.DataFrame()
                for enc in ("utf-8-sig", "utf-8", "latin1"):
                    try:
                        df_em_est = pd.read_csv(io.BytesIO(raw_est), sep=None, engine="python", encoding=enc, dtype=str, on_bad_lines="skip")
                        break
                    except Exception:
                        continue
                if df_em_est.empty:
                    st.error("Não foi possível ler o CSV.")
                else:
                    st.success(f"{len(df_em_est)} emenda(s) estadual(is) carregada(s)!")
                    col_dep = encontrar_coluna(df_em_est, ["Deputado", "Autor", "Parlamentar", "NM_PARLAMENTAR", "Autoria"])
                    col_vprev = encontrar_coluna(df_em_est, ["Valor Previsto", "Previsto", "Valor Indicado", "Valor", "VL_PREVISTO"])
                    col_vreal = encontrar_coluna(df_em_est, ["Valor Realizado", "Valor Pago", "Realizado", "Pago", "VL_PAGO"])

                    if col_vprev:
                        df_em_est["_VP"] = df_em_est[col_vprev].apply(converter_numero)
                    if col_vreal:
                        df_em_est["_VR"] = df_em_est[col_vreal].apply(converter_numero)

                    if col_dep and col_vprev:
                        agg_dict = {"Qtd_Emendas": (col_dep, "count"), "Previsto": ("_VP", "sum")}
                        if col_vreal:
                            agg_dict["Realizado_Pago"] = ("_VR", "sum")
                        resumo_dep = df_em_est.groupby(col_dep, as_index=False).agg(**agg_dict).sort_values("Previsto", ascending=False)
                        st.markdown("**Resumo por Deputado Estadual:**")
                        st.dataframe(resumo_dep, use_container_width=True)

                    st.dataframe(df_em_est.drop(columns=["_VP", "_VR"], errors="ignore"), use_container_width=True)
            except Exception as e:
                st.error(f"Erro ao processar arquivo: {e}")

    st.divider()

    # 3) CONVÊNIOS FEDERAIS, EMENDAS FEDERAIS & LISTA SUJA (CGU)
    st.markdown("### 3️⃣ Convênios Federais, Emendas Federais & Lista Suja (CGU)")
    if not token_cgu:
        st.info("Chave CGU não configurada.")
    else:
        col_cgu1, col_cgu2 = st.columns(2)
        with col_cgu1:
            if st.button("🔎 Buscar Convênios Federais (IBGE 4316956)"):
                df_cv, err_cv = buscar_convenios_cgu(IBGE_SMH, data_ini.strftime("%d/%m/%Y"), data_fim.strftime("%d/%m/%Y"), token_cgu)
                if err_cv: st.error(err_cv)
                elif df_cv.empty: st.info("Nenhum convênio nesse período (amplie a Data Inicial na barra lateral).")
                else: st.dataframe(df_cv, use_container_width=True)
        with col_cgu2:
            autor_busca = st.text_input("Nome do Parlamentar Federal:")
            if st.button("🔎 Buscar Emendas do Parlamentar Federal"):
                df_em, err_em = buscar_emendas_cgu(ano_ref, autor_busca, token_cgu)
                if err_em: st.error(err_em)
                elif df_em.empty: st.info("Nenhuma emenda retornada.")
                else: st.dataframe(df_em, use_container_width=True)

        st.divider()
        st.markdown("#### 🚨 Consulta Avulsa na Lista Suja Federal (CEIS / CNEP)")
        st.info(
            "**Como usar:** Na Aba 1, o sistema já verifica automaticamente os maiores fornecedores do ano na Lista Suja. "
            "Use esta caixinha avulsa quando quiser checar: **(1)** uma empresa nova participando de uma licitação no PNCP/Edital; "
            "**(2)** uma empresa de fora da cidade contratada sem licitação; ou **(3)** o CPF de um sócio de empresa suspeita."
        )
        doc_av = st.text_input("Digite o CPF ou CNPJ para verificar se está punido/inidôneo no Governo Federal:")
        if st.button("🔍 Consultar Lista Suja"):
            ach = consultar_sancoes_cgu(doc_av, token_cgu)
            if ach: st.error(f"ALERTA! Registro encontrado em: {', '.join(ach)}")
            else: st.success("Nada consta no CEIS ou CNEP.")

# ------------------------------------------------------------------------------
# ABA 4: LICITAÇÕES & CONTRATOS
# ------------------------------------------------------------------------------
with aba4:
    st.subheader("Licitações e Contratos (2024–2026) — PNCP + TCE-RS LicitaCon")
    modo_aba4 = st.radio(
        "Escolha a consulta:",
        ["PNCP — Busca Rápida Unificada (Sem 429)", "TCE-RS LicitaCon (Automático ou Upload ZIP)"],
        horizontal=True,
    )

    if modo_aba4.startswith("PNCP"):
        st.caption("Usa o buscador oficial unificado do PNCP (`api/search`), trazendo editais e contratos de todas as modalidades em apenas 2 requisições.")
        if st.button("🔎 Buscar Editais e Contratos no PNCP", type="primary"):
            with st.spinner("Consultando buscador oficial do PNCP..."):
                editais, err_ed = buscar_pncp_search(orgao_info["cnpj"], "edital")
                contratos, err_ct = buscar_pncp_search(orgao_info["cnpj"], "contrato")

            if err_ed: st.warning(err_ed)
            st.markdown(f"#### 📢 Editais / Licitações encontrados no PNCP: **{len(editais)}**")
            if editais:
                linhas_e = []
                for it in editais:
                    num_ctrl = it.get("numero_controle_pncp", "")
                    mod = str(it.get("modalidade_licitacao_nome") or it.get("modalidade_nome") or "")
                    val = converter_numero(it.get("valor_global") or it.get("valor_estimado"))
                    alerta = "🟠 Compra direta >= R$ 50 mil" if ("Dispensa" in mod or "Inexigibilidade" in mod) and val >= 50000 else "🟢 Regular"
                    linhas_e.append({
                        "Alerta": alerta,
                        "Publicação": str(it.get("data_publicacao_pncp") or it.get("createdAt") or "")[:10],
                        "Modalidade": mod,
                        "Situação": it.get("situacao_nome", ""),
                        "Título / Processo": it.get("title", ""),
                        "Valor": val,
                        "Objeto": it.get("description", ""),
                        "Link PNCP": montar_link_pncp(num_ctrl, "editais"),
                    })
                df_pe = pd.DataFrame(linhas_e)
                st.dataframe(df_pe, use_container_width=True, column_config={"Link PNCP": st.column_config.LinkColumn("Abrir no PNCP"), "Valor": st.column_config.NumberColumn(format="R$ %.2f")})

            if err_ct: st.warning(err_ct)
            st.markdown(f"#### 📄 Contratos encontrados no PNCP: **{len(contratos)}**")
            if contratos:
                linhas_c = []
                for it in contratos:
                    num_ctrl = it.get("numero_controle_pncp", "")
                    linhas_c.append({
                        "Publicação": str(it.get("data_publicacao_pncp") or it.get("createdAt") or "")[:10],
                        "Título": it.get("title", ""),
                        "Valor": converter_numero(it.get("valor_global") or it.get("valor_estimado")),
                        "Objeto": it.get("description", ""),
                        "Link PNCP": montar_link_pncp(num_ctrl, "contratos"),
                    })
                df_pc = pd.DataFrame(linhas_c)
                st.dataframe(df_pc, use_container_width=True, column_config={"Link PNCP": st.column_config.LinkColumn("Abrir no PNCP"), "Valor": st.column_config.NumberColumn(format="R$ %.2f")})
    else:
        tipo_lc = st.selectbox("Tipo de arquivo", ["licitacao", "contrato"])
        if st.button("📥 Tentar baixar direto do TCE-RS", type="primary"):
            df_lc, url_lc, err_lc = buscar_licitacon_por_orgao(tipo_lc, orgao_info["tce_rs"])
            if err_lc or df_lc.empty:
                st.warning(f"TCE-RS bloqueou na nuvem ({err_lc}). Baixe pelo link abaixo no seu navegador e arraste aqui:")
            else:
                col_ano = encontrar_coluna(df_lc, ["ANO_LICITACAO", "ANO_CONTRATO", "NR_ANO_CONTRATO", "ANO"])
                if col_ano: df_lc = df_lc.sort_values(col_ano, ascending=False)
                st.dataframe(df_lc.head(500), use_container_width=True)

        url_lc_org = f"https://dados.tce.rs.gov.br/dados/licitacon/{tipo_lc}/orgao/{orgao_info['tce_rs']}.csv.zip"
        url_lc_ano = f"https://dados.tce.rs.gov.br/dados/licitacon/{tipo_lc}/ano/{ano_ref}.csv.zip"
        st.markdown(
            f"👉 **[Baixar {tipo_lc} por Órgão ({orgao_info['tce_rs']}.csv.zip)]({url_lc_org})** | "
            f"**[Baixar Consolidado {ano_ref} ({ano_ref}.csv.zip)]({url_lc_ano})**"
        )
        arq_lc_up = st.file_uploader("Enviar ZIP/CSV do LicitaCon baixado:", type=["zip", "csv"], key="up_lic_tcers")
        if arq_lc_up is not None:
            alvo_nome = "CONTRATO" if tipo_lc == "contrato" else "LICITAC"
            df_lc_up = ler_arquivo_tcers_enviado(arq_lc_up, alvo_nome)
            if not df_lc_up.empty:
                col_org = encontrar_coluna(df_lc_up, ["CD_ORGAO", "COD_ORGAO", "CD_ORGAO_GESTOR"])
                if col_org and len(df_lc_up) > 5000:
                    df_lc_up = df_lc_up[df_lc_up[col_org].astype(str).str.strip() == orgao_info["tce_rs"]]
                st.success(f"{len(df_lc_up)} registro(s) carregados!")
                st.dataframe(df_lc_up.head(500), use_container_width=True)
                st.download_button("📥 Baixar Filtrado (CSV)", df_lc_up.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), f"licitacon_{tipo_lc}_smh.csv", "text/csv")

# ------------------------------------------------------------------------------
# ABA 5: OBRAS PÚBLICAS
# ------------------------------------------------------------------------------
with aba5:
    st.subheader(f"🏗️ Fiscalização de Obras, Reformas e Pavimentação — {orgao_nome} ({ano_ref})")

    col_o1, col_o2 = st.columns(2)
    with col_o1:
        st.markdown("### 1️⃣ Obras direto da Prefeitura (Multi24 — Funciona na Nuvem!)")
        if st.button(f"🏛️ Buscar Obras no Razão da Prefeitura ({ano_ref})", type="primary"):
            with st.spinner("Consultando lançamentos da Prefeitura (Multi24)..."):
                df_raz_ob, err_ro = buscar_multi24_razao(ano_ref, limit=2000, offset=0)
            if err_ro: st.error(err_ro)
            elif df_raz_ob.empty: st.info("Sem lançamentos retornados.")
            else:
                df_ob_m24 = df_raz_ob[df_raz_ob.get("historico", pd.Series(dtype=str)).astype(str).str.upper().str.contains(TERMOS_OBRAS, na=False)]
                st.session_state["df_ob_m24"] = df_ob_m24

        if "df_ob_m24" in st.session_state:
            df_om = st.session_state["df_ob_m24"]
            st.metric("Lançamentos de Obras/Reformas (Multi24)", len(df_om))
            st.dataframe(df_om, use_container_width=True)

    with col_o2:
        st.markdown("### 2️⃣ Obras nos Empenhos do TCE-RS (se já carregou na Aba 1)")
        if "emp_df" in st.session_state and not st.session_state["emp_df"].empty:
            df_emp_ob = st.session_state["emp_df"]
            col_hist = encontrar_coluna(df_emp_ob, ["Historico", "HISTORICO", "DS_HISTORICO", "DESCRICAO"])
            col_val = encontrar_coluna(df_emp_ob, ["Vl_Empenho", "VL_EMPENHO", "VL_EMPENHADO"])
            df_ob_loc = df_emp_ob[df_emp_ob[col_hist].astype(str).str.upper().str.contains(TERMOS_OBRAS, na=False)] if col_hist else df_emp_ob
            st.metric("Empenhos de Obras (TCE-RS)", len(df_ob_loc))
            if col_val: st.metric("Total Reservado", formatar_reais(df_ob_loc[col_val].apply(converter_numero).sum()))
            st.dataframe(df_ob_loc, use_container_width=True)
            st.download_button("📥 Baixar Obras TCE-RS (CSV)", df_ob_loc.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), f"obras_smh_{ano_ref}.csv", "text/csv")
        else:
            st.info("Rode ou envie o arquivo de Empenhos do TCE-RS na **Aba 1** e todas as obras aparecerão automaticamente aqui também!")

    st.divider()
    st.markdown("### 3️⃣ Painel Gerencial Obrasgov.br (Migração Governamental 2026–2027)")
    st.markdown("🔗 **[Abrir Painel Oficial do Obrasgov.br no navegador](https://www.gov.br/transferegov/pt-br/obrasgov)**")

# ------------------------------------------------------------------------------
# ABA 6: ELEIÇÕES & DOADORES
# ------------------------------------------------------------------------------
with aba6:
    st.subheader("🗳️ Eleições Municipais 2024 & Doadores de Campanha (TSE)")
    st.markdown("Lista **Prefeito, Vice e Vereadores** de Santa Maria do Herval (`UE 86207`) via repositório oficial aberto **`cdn.tse.jus.br`**.")

    if st.button("🗳️ Carregar Candidatos e Eleitos de Santa Maria do Herval (2024)", type="primary"):
        with st.spinner("Buscando candidatos de Santa Maria do Herval no TSE..."):
            df_cand, origem_tse, err_cand = buscar_candidatos_tse_2024(TSE_SMH)
        if err_cand and df_cand.empty: st.error(err_cand)
        elif df_cand.empty: st.info("Nenhum candidato retornado.")
        else:
            st.session_state["df_cand_tse"] = df_cand
            st.session_state["origem_tse"] = origem_tse

    if "df_cand_tse" in st.session_state and not st.session_state["df_cand_tse"].empty:
        df_cand = st.session_state["df_cand_tse"]
        st.caption(f"📡 **Fonte:** {st.session_state.get('origem_tse', 'TSE')}")
        eleitos = df_cand[df_cand["Resultado"].astype(str).str.upper().str.contains("ELEITO", na=False) & ~df_cand["Resultado"].astype(str).str.upper().str.contains("NÃO ELEITO|NAO ELEITO", na=False)]
        t1, t2 = st.columns(2)
        t1.metric("Candidatos em Santa Maria do Herval (2024)", len(df_cand))
        t2.metric("Eleitos listados", len(eleitos))

        df_cand_v = eleitos if st.checkbox("Mostrar apenas ELEITOS", value=False) else df_cand
        cols_esc = [c for c in ["cod_cargo", "id", "num_partido"] if c in df_cand_v.columns]
        st.dataframe(df_cand_v.drop(columns=cols_esc), use_container_width=True, column_config={"Link TSE": st.column_config.LinkColumn("Abrir Doadores e Bens no TSE")})
        st.download_button("📥 Baixar Candidatos 2024 (CSV)", df_cand_v.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), "candidatos_smh_2024.csv", "text/csv")

        st.divider()
        opcoes_cand = {f"{r['Cargo']} — {r['Nome na Urna']} ({r['Partido']}) [{r['Resultado']}]": r for _, r in df_cand_v.iterrows()}
        cand_row = opcoes_cand[st.selectbox("Ver ficha oficial completa com Doadores e Bens no TSE:", list(opcoes_cand.keys()))]
        st.markdown(f"👉 **[Abrir Doadores e Bens de {cand_row['Nome na Urna']} direto no site do TSE (abre no seu navegador!)]({cand_row['Link TSE']})**")

    st.divider()
    st.markdown("### 📂 Cruzamento Automático de Doadores via CSV Oficial do TSE")
    st.markdown(
        "1. Baixe em **[dadosabertos.tse.jus.br](https://dadosabertos.tse.jus.br)** o arquivo `receitas_candidatos_2024_RS.csv` (ou dentro do ZIP de Prestação de Contas 2024).\n"
        "2. Envie aqui abaixo — o sistema separa Santa Maria do Herval (`86207`) e cruza com os fornecedores da Aba 1."
    )
    arq_tse = st.file_uploader("Enviar CSV (ou ZIP) de Receitas Eleitorais do TSE", type=["csv", "zip"], key="up_tse_rec")
    if arq_tse is not None:
        try:
            filtrar_smh = st.checkbox("Filtrar apenas Santa Maria do Herval (UE 86207)", value=True)
            partes = []
            if arq_tse.name.lower().endswith(".zip"):
                zf_t = zipfile.ZipFile(io.BytesIO(arq_tse.getvalue()))
                arq_csv_t = next((n for n in zf_t.namelist() if "RS" in n.upper() and n.upper().endswith(".CSV")), None)
                fonte_stream = zf_t.open(arq_csv_t) if arq_csv_t else None
            else:
                fonte_stream = io.BytesIO(arq_tse.getvalue())

            if fonte_stream is not None:
                for ch in pd.read_csv(fonte_stream, sep=";", encoding="latin1", dtype=str, chunksize=30000, on_bad_lines="skip"):
                    if filtrar_smh and "SG_UE" in ch.columns:
                        ch = ch[ch["SG_UE"].astype(str).str.strip().str.lstrip("0") == TSE_SMH.lstrip("0")]
                    if not ch.empty:
                        partes.append(ch)
                df_tse_up = pd.concat(partes, ignore_index=True) if partes else pd.DataFrame()
                st.success(f"{len(df_tse_up)} registro(s) de doações encontrados!")
                if not df_tse_up.empty:
                    termo_tse = st.text_input("Filtrar por nome do doador, CPF/CNPJ ou candidato:")
                    df_tse_show = df_tse_up[df_tse_up.astype(str).apply(lambda s: s.str.contains(termo_tse, case=False, na=False)).any(axis=1)] if termo_tse else df_tse_up
                    st.dataframe(df_tse_show.head(300), use_container_width=True)

                    if "todos_credores" in st.session_state and st.button("🕸️ Cruzar Doadores deste arquivo com Fornecedores da Prefeitura (Aba 1)"):
                        col_doc_d = encontrar_coluna(df_tse_up, ["NR_CPF_CNPJ_DOADOR"])
                        if col_doc_d:
                            docs_pref = set(st.session_state["todos_credores"]["_DOC"].tolist())
                            df_tse_up["_DOC_D"] = df_tse_up[col_doc_d].apply(normalizar_documento)
                            ach = df_tse_up[df_tse_up["_DOC_D"].isin(docs_pref)]
                            if ach.empty: st.info("Nenhuma coincidência direta por CNPJ encontrada.")
                            else:
                                st.warning(f"🟠 {len(ach)} doação(ões) ligadas a CNPJs fornecedores da Prefeitura!")
                                st.dataframe(ach, use_container_width=True)
        except Exception as e:
            st.error(f"Erro ao ler arquivo do TSE: {e}")

# ------------------------------------------------------------------------------
# ABA 7: DIÁRIOS OFICIAIS, PORTAL DA PREFEITURA (MULTI24) & BASES TCE-RS
# ------------------------------------------------------------------------------
with aba7:
    st.subheader("📰 Diários Oficiais, Portal da Prefeitura (Multi24) e Bases TCE-RS")

    st.markdown("### 1️⃣ Diários Oficiais (Acesso Direto & Querido Diário)")
    st.markdown(
        "📌 **Canais oficiais onde Santa Maria do Herval publica atos (funcionam 100%):**  \n"
        "👉 **[Diário Oficial dos Municípios do RS (FAMURS)](https://www.diariomunicipal.com.br/famurs/)** | "
        "**[Portal Oficial de Santa Maria do Herval](https://www.santamariadoherval.rs.gov.br)** | "
        "**[Diário Oficial do Estado (DOE-RS)](https://www.diariooficial.rs.gov.br/)**"
    )

    with st.expander("📰 Testar Busca no Querido Diário (para cidades grandes do RS indexadas)"):
        municipios_rs_qd = buscar_municipios_rs_ibge()
        cid_qd = st.selectbox("Município:", options=list(municipios_rs_qd.keys()), index=list(municipios_rs_qd.keys()).index("Porto Alegre") if "Porto Alegre" in municipios_rs_qd else 0, key="sel_cid_qd")
        termo_qd = st.text_input("Palavra-chave:", value="dispensa")
        if st.button("📰 Consultar Querido Diário"):
            ibge_qd = municipios_rs_qd[cid_qd]
            ok_qd, base_qd, total_qd, err_qd = verificar_cobertura_querido_diario(ibge_qd)
            if not ok_qd:
                st.warning(f"{err_qd} Use o link oficial da FAMURS acima.")
            elif total_qd == 0:
                st.info(f"**{cid_qd}** ainda possui `0` edições indexadas no Querido Diário. Use o portal da FAMURS.")
            else:
                gazs, err_gz = buscar_diarios_querido_diario(base_qd, ibge_qd, termo_qd, data_ini, data_fim)
                if err_gz: st.error(err_gz)
                elif not gazs: st.info("Nenhuma edição encontrada.")
                else:
                    for g in gazs:
                        with st.expander(f"📄 {g.get('date', '')} — Edição {g.get('edition', 's/n')}"):
                            st.markdown(f"🔗 [Abrir PDF]({g.get('url', '#')})")
                            for exc in g.get("excerpts", []): st.markdown(f"> ...{exc}...")

    st.divider()
    st.markdown(f"### 2️⃣ Portal da Prefeitura (Multi24 XML — Funciona 100% na Nuvem!) — {ano_ref}")
    c_m1, c_m2 = st.columns(2)
    with c_m1:
        if st.button("📥 Carregar Receitas da Prefeitura (Multi24)"):
            df_r, err_r = buscar_multi24_receitas(ano_ref)
            if err_r: st.error(err_r)
            else: st.session_state["m24_rec"] = df_r
        if "m24_rec" in st.session_state and not st.session_state["m24_rec"].empty:
            df_r = st.session_state["m24_rec"]
            if "arrecadacao" in df_r.columns: st.metric("Total Arrecadado", formatar_reais(df_r["arrecadacao"].sum()))
            st.dataframe(df_r, use_container_width=True)
            st.download_button("📥 Baixar Receitas (CSV)", df_r.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), f"receitas_multi24_{ano_ref}.csv", "text/csv")

    with c_m2:
        lim = st.number_input("Limite de lançamentos (Razão Prefeitura)", 100, 3000, 500, 100)
        if st.button("📥 Carregar Razão da Prefeitura (Multi24)"):
            df_z, err_z = buscar_multi24_razao(ano_ref, limit=int(lim))
            if err_z: st.error(err_z)
            else: st.session_state["m24_raz"] = df_z
        if "m24_raz" in st.session_state and not st.session_state["m24_raz"].empty:
            df_z = st.session_state["m24_raz"]
            filtro_z = st.text_input("Filtrar histórico Multi24:")
            df_zv = df_z[df_z.astype(str).apply(lambda s: s.str.contains(filtro_z, case=False, na=False)).any(axis=1)] if filtro_z else df_z
            st.dataframe(df_zv, use_container_width=True)
            st.download_button("📥 Baixar Razão (CSV)", df_zv.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), f"razao_multi24_{ano_ref}.csv", "text/csv")

    st.divider()
    st.markdown(f"### 3️⃣ Bases Brutas TCE-RS — {orgao_nome} ({ano_ref})")
    st.caption(
        f"Links diretos para baixar no seu navegador se o TCE-RS bloquear a nuvem (HTTP 403): "
        f"[Empenhos {ano_ref}](https://dados.tce.rs.gov.br/dados/municipal/empenhos/{ano_ref}/{orgao_info['tce_rs']}.csv.zip) | "
        f"[Balancete {ano_ref}](https://dados.tce.rs.gov.br/dados/municipal/balancete-despesa/{ano_ref}/{orgao_info['tce_rs']}.csv)"
    )
    b1, b2 = st.columns(2)
    with b1:
        if st.button("📊 Baixar Todos os Empenhos (TCE-RS)"):
            df_eb, url_eb, err_eb = buscar_empenhos_tcers(ano_ref, orgao_info["tce_rs"])
            if err_eb or df_eb.empty: st.warning(f"Indisponível na nuvem ({err_eb}). Use o link direto acima e envie na Aba 1.")
            else:
                st.success(f"{len(df_eb)} empenhos!")
                st.dataframe(df_eb.head(500), use_container_width=True)
                st.download_button("📥 Baixar CSV", df_eb.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig"), f"empenhos_{orgao_info['tce_rs']}_{ano_ref}.csv", "text/csv")
    with b2:
        if st.button("📊 Carregar Balancete Contábil (TCE-RS)"):
            df_b, url_b, err_b = buscar_balancete_tcers(ano_ref, orgao_info["tce_rs"])
            if err_b or df_b.empty: st.warning(f"Indisponível na nuvem ({err_b}). Use o link direto acima.")
            else:
                st.dataframe(df_b.head(500), use_container_width=True)
