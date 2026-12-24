"""SIGEAC Tramitação v1.14 — SharePoint Live CRUD + Patch Delta + KPIs de Tramitação + 3 Camadas."""

import io
import json
import os
import re
import time
from datetime import date, timedelta
import pandas as pd
import streamlit as st

from core.auth import (
    carregar_credenciais_secrets,
    encerrar_sessao,
    gerar_e_enviar_otp,
    hash_senha_pbkdf2,
    permissoes_do_perfil,
    renderizar_gate_login_streamlit,
    salvar_token_sharepoint,
    validar_politica_senha,
    verificar_otp,
)
from core.config import (
    APP_NAME,
    APP_SUBTITLE,
    APP_VERSION,
    DEFAULT_GOV_PARAMS,
    ESTADOS_INVESTIGACAO,
    LISTA_UFS,
    ORIGENS_MARINHAS,
    ORIGENS_TERRESTRES,
    PERFIS_SIGEAC,
)
from core.copilot_bridge import (
    build_copilot_prompt_analise,
    build_copilot_prompt_novo_produto_laudo,
)
from core.database import (
    DEFAULT_DB_PATH,
    _normalize_text,
    build_power_automate_payload,
    calcular_estado_investigacao,
    check_duplicate_in_df,
    compute_kpis_tramitacao,
    compute_metas_gdaem,
    delete_incidente,
    generate_next_id,
    init_db,
    load_table_df,
    lookup_empresa,
    lookup_jurisdicao,
    lookup_produto,
    mascarar_nome_servidor_lgpd,
    update_incidente_andamento,
    upsert_empresa,
    upsert_incidente,
)
from core.doc_generator import (
    MOTIVOS_DESPACHO_M16A,
    build_bacia_history_table_html,
    render_despacho_simplificado_m16a,
    render_email_from_text,
    render_html_from_text,
)
from core.geo_marinho import analisar_ponto_marinho
from core.geo_offline import construir_mapa_incidentes_plotly
from core.geo_terrestre import analisar_ponto_terrestre, recalcular_risco_terrestre_lote, viaprev_fonte_configurada
from core.incremental_import import extrair_novos_registros_excel
from core.library_store import SigeacLibraryStore
from core.risk_engine import evaluate_risk, evaluate_risk_multi, load_onu_table
from core.router import route_incident
from core.sei_parser import comparar_com_registro_existente, parse_sei_bundle
from core.sharepoint_store import (
    aplicar_delta_local_df,
    carregar_bases_sispnapa,
    excluir_incidente_sp,
    ler_incidentes_sp_df,
    permitir_acao_sem_duplo_clique,
    upsert_incidente_sp,
)
from core.unit_config import build_unit_config

st.set_page_config(
    page_title=f"{APP_NAME} {APP_VERSION}",
    page_icon="🛡️",
    layout="wide",
)

init_db(DEFAULT_DB_PATH)


@st.cache_data(ttl=600, show_spinner=False)
def _cached_bases_sispnapa(url_eq: str, url_un: str, wh_key: str):
    return carregar_bases_sispnapa(url_eq, url_un, wh_key)


@st.cache_data(ttl=600, show_spinner=False)
def _cached_camada_config(url_arq: str, wh_key: str, usar_sp: bool, uf: str):
    store = SigeacLibraryStore(url_arq, wh_key, usar_sharepoint=usar_sp)
    cfg_raw = store.load_unit_config_json(uf)
    fluxos = store.load_unit_fluxos(uf)
    cat_nac = store.load_catalogo_nacional()
    lics = store.load_licencas_federais()
    jurs = store.load_unit_jurisdicoes(uf)
    vocab = store.load_unit_vocabulario(uf)
    prods_cat = store.load_unit_produtos_catalogo(uf)
    emps_cat = store.load_unit_empresas_catalogo(uf)
    return cfg_raw, fluxos, cat_nac, lics, jurs, vocab, prods_cat, emps_cat


@st.cache_data(ttl=600, show_spinner=False)
def _cached_read_text(url_arq: str, wh_key: str, usar_sp: bool, escopo: str, subcaminho: str, uf: str):
    store = SigeacLibraryStore(url_arq, wh_key, usar_sharepoint=usar_sp)
    txt, ok = store.read_text(escopo, subcaminho, uf=uf)
    return txt if ok else ""


@st.cache_data(ttl=600, show_spinner=False)
def _cached_read_json(url_arq: str, wh_key: str, usar_sp: bool, escopo: str, subcaminho: str, uf: str):
    store = SigeacLibraryStore(url_arq, wh_key, usar_sharepoint=usar_sp)
    data, ok = store.read_json(escopo, subcaminho, uf=uf)
    return data if (ok and isinstance(data, dict)) else {}



@st.cache_data(ttl=1800, show_spinner=False)
def _cached_geo_terrestre(lat: float, lon: float, uf: str, gh_base: str, gh_token: str):
    return analisar_ponto_terrestre(
        lat=lat, lon=lon, uf=uf,
        github_base_url=gh_base, github_token=gh_token,
    )


def _limpar_todos_caches():
    _cached_bases_sispnapa.clear()
    _cached_camada_config.clear()
    _cached_read_text.clear()
    _cached_read_json.clear()
    _cached_geo_terrestre.clear()
    st.session_state.pop("df_incidentes_sp", None)
    st.session_state.pop("df_incidentes_sp_ok", None)


def _lookup_empresa_unificado(cnpj: str, empresa_nome: str, emps_cat: list, lics_nac: list):
    """Busca empresa/licença por CNPJ (exato ou raiz 8 dígitos) ou nome normalizado em:
    1) empresas_catalogo.json da UF -> 2) licencas_federais.json (Nacional) -> 3) SQLite local."""
    dig = "".join(c for c in str(cnpj or "") if c.isdigit())
    nm_norm = _normalize_text(empresa_nome) if empresa_nome else ""

    def _buscar_lista(lista: list, fonte: str):
        if not lista:
            return None
        by_root, by_name = None, None
        for item in lista:
            if not isinstance(item, dict):
                continue
            i_dig = "".join(c for c in str(item.get("cnpj") or "") if c.isdigit())
            i_nm = _normalize_text(item.get("empresa") or "")
            if dig and i_dig and i_dig == dig:
                return {**item, "_fonte_empresa": fonte}
            if dig and len(dig) >= 8 and i_dig and i_dig[:8] == dig[:8] and by_root is None:
                by_root = {**item, "_fonte_empresa": fonte}
            if nm_norm and i_nm and i_nm == nm_norm and by_name is None:
                by_name = {**item, "_fonte_empresa": fonte}
        return by_root or by_name

    hit = _buscar_lista(emps_cat, "unidade")
    if hit:
        return hit
    hit_nac = _buscar_lista(lics_nac, "nacional")
    if hit_nac:
        return {
            "cnpj": hit_nac.get("cnpj", cnpj),
            "empresa": hit_nac.get("empresa", ""),
            "licenciamento": hit_nac.get("licenciamento") or "Federal",
            "emails": hit_nac.get("emails", ""),
            "nro_lo": hit_nac.get("nro_lo", ""),
            "processo_lo": hit_nac.get("processo_lo", ""),
            "cond_comunicacao": hit_nac.get("cond_comunicacao", ""),
            "cond_relatorio": hit_nac.get("cond_relatorio", ""),
            "prazo_relatorio_dias": hit_nac.get("prazo_relatorio_dias", 30),
            "_fonte_empresa": "nacional",
        }
    if cnpj:
        hit_db = lookup_empresa(cnpj)
        if hit_db:
            return {**hit_db, "_fonte_empresa": "sqlite"}
    return None




_EMP_OUTRA_OPC = "➕ Outra (digitar manualmente)"


def _construir_catalogo_empresas(emps_cat: list, lics_nac: list):
    """Retorna (opcs_nomes, emp_by_name) unificando empresas_catalogo.json (UF) + licencas_federais.json (Nacional)."""
    emp_by_name = {}
    seen_cnpj = set()
    for fonte, lista in (("unidade", emps_cat or []), ("nacional", lics_nac or [])):
        for it in lista:
            if not isinstance(it, dict):
                continue
            nm = str(it.get("empresa") or "").strip()
            if not nm:
                continue
            dig = "".join(c for c in str(it.get("cnpj") or "") if c.isdigit())
            if dig and dig in seen_cnpj:
                continue
            if nm not in emp_by_name:
                emp_by_name[nm] = {
                    **it,
                    "licenciamento": it.get("licenciamento") or ("Federal" if fonte == "nacional" else ""),
                    "_fonte_empresa": fonte,
                }
                if dig:
                    seen_cnpj.add(dig)
    opcs_nomes = ["", _EMP_OUTRA_OPC] + sorted(emp_by_name.keys(), key=lambda s: s.lower())
    return opcs_nomes, emp_by_name


def _sync_empresa_para_cnpj(pfx: str, emp_by_name: dict):
    """Callback on_change do selectbox de Empresa: preenche automaticamente CNPJ e Licenciamento."""
    sel = str(st.session_state.get(f"{pfx}_emp_sel") or "").strip()
    hit = emp_by_name.get(sel)
    if hit:
        st.session_state[f"{pfx}_cnpj"] = str(hit.get("cnpj") or "").strip()
        lic_h = str(hit.get("licenciamento") or "").strip()
        if lic_h in {"Federal", "Estadual", "Municipal"}:
            st.session_state[f"{pfx}_lic"] = lic_h


def _sync_cnpj_para_empresa(pfx: str, emps_cat: list, lics_nac: list, emp_by_name: dict):
    """Callback on_change do campo CNPJ: preenche automaticamente Empresa e Licenciamento se cadastrada."""
    cnpj_v = str(st.session_state.get(f"{pfx}_cnpj") or "").strip()
    if not cnpj_v:
        return
    hit = _lookup_empresa_unificado(cnpj_v, "", emps_cat, lics_nac)
    if hit and str(hit.get("empresa") or "").strip():
        nm_h = str(hit["empresa"]).strip()
        if nm_h in emp_by_name:
            st.session_state[f"{pfx}_emp_sel"] = nm_h
        else:
            st.session_state[f"{pfx}_emp_sel"] = _EMP_OUTRA_OPC
            st.session_state[f"{pfx}_emp_txt"] = nm_h
        lic_h = str(hit.get("licenciamento") or "").strip()
        if lic_h in {"Federal", "Estadual", "Municipal"}:
            st.session_state[f"{pfx}_lic"] = lic_h
    else:
        # Se havia uma empresa cadastrada selecionada cujo CNPJ não corresponde mais, muda para digitação manual
        sel_cur = str(st.session_state.get(f"{pfx}_emp_sel") or "").strip()
        if sel_cur in emp_by_name:
            dig_cur = "".join(c for c in str(emp_by_name[sel_cur].get("cnpj") or "") if c.isdigit())
            dig_new = "".join(c for c in cnpj_v if c.isdigit())
            if dig_cur and dig_new and dig_cur != dig_new:
                st.session_state[f"{pfx}_emp_sel"] = _EMP_OUTRA_OPC
                st.session_state[f"{pfx}_emp_txt"] = ""


def _lookup_jurisdicao_unificado(municipio: str, jurs_json: dict) -> str:
    if not municipio:
        return ""
    norm = _normalize_text(municipio)
    if isinstance(jurs_json, dict) and norm in jurs_json:
        return str(jurs_json[norm].get("jurisdicao") or "")
    return lookup_jurisdicao(municipio)


# ------------------------------------------------------------------
# 1. CREDENCIAIS & GATE DE AUTENTICAÇÃO
# ------------------------------------------------------------------
LOCAL_MODE = os.environ.get("SIGEAC_LOCAL_MODE", "").strip() == "1"

try:
    pa_sec = st.secrets.get("power_automate", {})
    vp_sec = st.secrets.get("viaprev", {})
    creds = carregar_credenciais_secrets(st.secrets)
    creds["url_arquivos"] = str(pa_sec.get("URL_FLOW_ARQUIVOS", "") or "").strip()
    viaprev_cfg = {
        "github_base_url": str(vp_sec.get("GITHUB_BASE_URL", "") or "").strip(),
        "github_token": str(vp_sec.get("GITHUB_TOKEN", "") or "").strip(),
        "app_url": str(vp_sec.get("APP_URL", "") or "").strip(),
    }
except Exception:
    creds = {
        "url_equipes": "", "url_unidades": "", "url_otp": "",
        "url_incidentes": "", "url_arquivos": "", "webhook_key": "",
        "admins": [], "overrides_perfis": {},
    }
    viaprev_cfg = {"github_base_url": "", "github_token": "", "app_url": ""}

if LOCAL_MODE:
    st.session_state.setdefault("autenticado", True)
    st.session_state.setdefault("email_logado", "modo.local@ibama.gov.br")
    st.session_state.setdefault("perfil_usuario", "Administrador")
    st.session_state.setdefault("uf_usuario", "SP")
    st.session_state.setdefault("nome_usuario", "Operador Local")
    st.session_state.setdefault("lotacao_usuario", "NUPAEM")
    st.session_state.setdefault("id_serv_logado", 0)
    df_servidores, df_unidades = pd.DataFrame(), pd.DataFrame()
else:
    if creds["url_equipes"] and creds["webhook_key"]:
        df_servidores, df_unidades = _cached_bases_sispnapa(
            creds["url_equipes"], creds["url_unidades"], creds["webhook_key"]
        )
    else:
        df_servidores, df_unidades = pd.DataFrame(), pd.DataFrame()

    renderizar_gate_login_streamlit(
        df_servidores=df_servidores,
        creds=creds,
        app_title=APP_NAME,
        app_subtitle=APP_SUBTITLE,
        app_version=APP_VERSION,
        on_clear_cache=_cached_bases_sispnapa.clear,
    )

_toast_msg = st.session_state.pop("_sigeac_toast", None)
if _toast_msg:
    st.toast(_toast_msg, icon="✅")

email_logado = st.session_state.get("email_logado", "")
perfil_real = st.session_state.get("perfil_usuario", "Visualização")
uf_real = st.session_state.get("uf_usuario", "SP")
nome_usuario = st.session_state.get("nome_usuario", "Servidor")
id_serv_logado = int(st.session_state.get("id_serv_logado", 0) or 0)

usar_sp_arq = (not LOCAL_MODE) and bool(creds.get("url_arquivos")) and bool(creds.get("webhook_key"))
usar_sp_inc = (not LOCAL_MODE) and bool(creds.get("url_incidentes")) and bool(creds.get("webhook_key"))

lib_store = SigeacLibraryStore(
    url_flow_arquivos=creds.get("url_arquivos", ""),
    webhook_key=creds.get("webhook_key", ""),
    usar_sharepoint=usar_sp_arq,
)


def _carregar_df_incidentes(forcar_reload: bool = False) -> pd.DataFrame:
    """Fonte única de verdade: SharePoint (SIGEAC_Incidentes) se conectado, senão SQLite local."""
    if usar_sp_inc:
        if forcar_reload or ("df_incidentes_sp" not in st.session_state):
            with st.spinner("Sincronizando incidentes com o SharePoint (SIGEAC_Incidentes)..."):
                df_sp, ok_sp, msg_sp = ler_incidentes_sp_df(
                    creds["url_incidentes"], creds["webhook_key"], max_paginas=25
                )
            st.session_state["df_incidentes_sp"] = df_sp
            st.session_state["df_incidentes_sp_ok"] = ok_sp
            if not ok_sp:
                st.warning(f"Falha ao ler SharePoint (`SIGEAC_Incidentes`): {msg_sp}")
        return st.session_state["df_incidentes_sp"].copy()
    return load_table_df("incidentes")


def _carregar_df_autuacoes() -> pd.DataFrame:
    if usar_sp_inc:
        return pd.DataFrame()  # Metas GDAEM lê automaticamente das colunas flat em SIGEAC_Incidentes
    return load_table_df("autuacoes")


# ------------------------------------------------------------------
# 2. SIDEBAR — Unidade, Fontes, Perfil/Simulador, Senha
# ------------------------------------------------------------------
st.sidebar.title(f"🛡️ {APP_NAME}")
st.sidebar.caption(f"{APP_VERSION} · SharePoint Live + 3 Camadas")

eh_admin_real = LOCAL_MODE or (email_logado.lower() in set(creds.get("admins", []))) or (perfil_real == "Administrador")
if eh_admin_real:
    with st.sidebar.expander("🧪 Simular Perfil / UF", expanded=False):
        perfil_usuario = st.selectbox("Perfil ativo:", PERFIS_SIGEAC, index=PERFIS_SIGEAC.index(perfil_real) if perfil_real in PERFIS_SIGEAC else 0)
        ufs_locais = lib_store.list_local_ufs()
        opcs_uf = sorted(set(ufs_locais + LISTA_UFS))
        uf_ativa = st.selectbox("Unidade (UF):", opcs_uf, index=opcs_uf.index(uf_real) if uf_real in opcs_uf else 0)
else:
    perfil_usuario = perfil_real
    uf_ativa = uf_real

cfg_raw, fluxos_cfg, cat_nac, lics_nac, jurs_json, vocab_json, prods_cat_json, emps_cat_json = _cached_camada_config(
    creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, uf_ativa
)
unit_cfg = build_unit_config(uf_ativa, cfg_raw)
opcs_empresas_unif, emp_by_name_unif = _construir_catalogo_empresas(emps_cat_json, lics_nac)
perms = permissoes_do_perfil(perfil_usuario)
sigla_unid = unit_cfg["sigla_unidade"]
prefixo_id = unit_cfg["prefixo_id"]
gov_cfg = {**DEFAULT_GOV_PARAMS, **(unit_cfg.get("governanca") or {})}
eq_cfg = unit_cfg.get("equipe_padrao") or {}

if st.sidebar.button("🔄 Atualizar Base / Config", use_container_width=True, key="btn_refresh_cfg"):
    _limpar_todos_caches()
    st.session_state["_sigeac_toast"] = "Base de incidentes, configurações e biblioteca atualizadas!"
    st.rerun()

if LOCAL_MODE:
    st.sidebar.warning("🖥️ Modo Local Offline (`SIGEAC_LOCAL_MODE=1`)")
elif perfil_usuario == "Administrador":
    st.sidebar.success(f"👑 Administrador ({sigla_unid})")
elif perfil_usuario == "Editor Regional":
    st.sidebar.success(f"🔓 Editor Regional ({sigla_unid})")
elif perfil_usuario == "Apoio / Terceirizado":
    st.sidebar.info(f"📝 Apoio / Terceirizado ({sigla_unid})")
else:
    st.sidebar.info(f"👁️ Visualização ({sigla_unid})")

st.sidebar.caption(f"🗄️ Base: **{'SharePoint (SIGEAC_Incidentes)' if usar_sp_inc else 'SQLite Local'}**")
st.sidebar.caption(f"📚 Modelos: **{lib_store.modo_fonte}**")
if fluxos_cfg.get("ativo") and fluxos_cfg.get("regras"):
    st.sidebar.caption(f"🧭 Fluxos: **{len(fluxos_cfg['regras'])} regra(s) de {uf_ativa}**")
else:
    st.sidebar.caption("🧭 Fluxos: **Modo Livre** *(sem regras locais)*")
vp_ativo = viaprev_fonte_configurada(github_base_url=viaprev_cfg["github_base_url"])
st.sidebar.caption(f"🚊 ViaPrev Geo: **{'Conectado (Sob Demanda)' if vp_ativo else 'Manual (configure [viaprev])'}**")

st.sidebar.markdown(f"👤 **{nome_usuario}**")
operador_nome = st.sidebar.text_input("Remetente (E-mails)", value=nome_usuario or eq_cfg.get("apoio_nome", "Apoio"))
operador_cargo = st.sidebar.text_input("Cargo do Remetente", value=("Apoio Administrativo" if perfil_usuario == "Apoio / Terceirizado" else f"Equipe {sigla_unid}"))
assinante_nome = st.sidebar.text_input("Assinante (Despachos/Ofícios)", value=eq_cfg.get("responsavel_nome", f"Responsável pelo {sigla_unid}"))
assinante_cargo = st.sidebar.text_input("Cargo do Assinante", value=eq_cfg.get("responsavel_cargo", f"Responsável pelo {sigla_unid}"))

bloco_info = (unit_cfg.get("blocos_assinatura") or {}).get("unidade") or {}
if bloco_info.get("id"):
    st.sidebar.caption(f"Bloco SEI: **{bloco_info.get('nome')} ({bloco_info.get('id')})**")

# Popover Troca de Senha
if not LOCAL_MODE and creds.get("url_otp"):
    with st.sidebar.popover("🔑 Trocar Minha Senha", use_container_width=True):
        et_tr = st.session_state.get("etapa_troca_senha", "definir")
        if et_tr == "definir":
            ns = st.text_input("Nova Senha (mín. 8 chars):", type="password", key="sg_ns")
            cs = st.text_input("Confirme a Nova Senha:", type="password", key="sg_cs")
            if st.button("📨 Enviar Código OTP", type="primary", use_container_width=True, key="sg_btn_otp_tr"):
                ok_p, msg_p = validar_politica_senha(ns, cs)
                if not ok_p:
                    st.error(msg_p)
                else:
                    ok_e, msg_e = gerar_e_enviar_otp(email_logado, nome_usuario, creds["url_otp"], creds["webhook_key"], st.session_state)
                    if ok_e:
                        st.session_state["temp_nova_senha_troca"] = ns
                        st.session_state["etapa_troca_senha"] = "validar"
                        st.rerun()
                    else:
                        st.error(msg_e)
        else:
            st.info(f"Código enviado para **{email_logado}**.")
            cod_tr = st.text_input("Código (6 dígitos):", max_chars=6, key="sg_cod_tr").strip()
            c_t1, c_t2 = st.columns(2)
            if c_t2.button("Cancelar", use_container_width=True, key="sg_canc_tr"):
                st.session_state["etapa_troca_senha"] = "definir"
                st.session_state.pop("temp_nova_senha_troca", None)
                st.rerun()
            if c_t1.button("Confirmar", type="primary", use_container_width=True, key="sg_ok_tr"):
                ok_o, msg_o = verificar_otp(cod_tr, st.session_state)
                if not ok_o:
                    st.error(msg_o)
                else:
                    srv_row = df_servidores[pd.to_numeric(df_servidores["ID_SERV"], errors="coerce").fillna(0).astype(int) == id_serv_logado]
                    if srv_row.empty:
                        st.error("Cadastro não localizado na lista Equipes.")
                    else:
                        ok_s, msg_s = salvar_token_sharepoint(
                            creds["url_equipes"], creds["webhook_key"],
                            srv_row.iloc[0].to_dict(), email_logado,
                            hash_senha_pbkdf2(st.session_state.get("temp_nova_senha_troca", "")),
                        )
                        if ok_s:
                            _cached_bases_sispnapa.clear()
                            st.session_state["etapa_troca_senha"] = "definir"
                            st.session_state.pop("temp_nova_senha_troca", None)
                            st.session_state["_sigeac_toast"] = "Senha atualizada com segurança (PBKDF2)!"
                            st.rerun()
                        else:
                            st.error(msg_s)

if not LOCAL_MODE and st.sidebar.button("🚪 Encerrar Sessão", use_container_width=True, key="sg_logout"):
    encerrar_sessao(st.session_state)
    st.rerun()

# Carrega base ativa uma única vez por execução
df_incidentes_vivo = _carregar_df_incidentes()
df_autuacoes_vivo = _carregar_df_autuacoes()


# ------------------------------------------------------------------
# 2.5 JANELAS MODAIS DE CADASTRO RÁPIDO (EMPRESA & PRODUTO — v1.12)
# ------------------------------------------------------------------

_OPCS_CLASSE_9966_T1 = [
    "A", "B", "C", "D", "OS",
    "Nociva - Bioacumulativa", "Nociva - Não Bioacumulativa",
    "Não Nociva - Bioacumulativa", "Não Nociva - Não Bioacumulativa",
    "Não Perigoso", "Inconclusivo", "Sem Informação", "Não se Aplica",
]


def _atributos_risco_catalogo(
    nome_prod: str,
    prods_cat_map: dict,
    onu_table: dict,
    onu_fallback: str = "",
) -> dict:
    """Resolve atributos de risco (ONU, Classe ONU, GHS e Classe 9.966/Provisória) a partir do catálogo da UF + tabela ONU/GHS."""
    nm = str(nome_prod or "").strip()
    cat_hit = prods_cat_map.get(nm.lower(), {}) if nm else {}
    nro_onu = str(cat_hit.get("nro_onu") or onu_fallback or "").strip()
    onu_hit = onu_table.get(nro_onu, {}) if nro_onu else {}

    cls_onu = str(cat_hit.get("classe_onu") or onu_hit.get("classe_onu") or "").strip()
    ghs = str(cat_hit.get("frases_ghs") or onu_hit.get("frases_ghs") or "").strip()
    c9966 = str(cat_hit.get("classe_9966") or cat_hit.get("nocividade_pura") or "Sem Informação").strip()
    if c9966 not in _OPCS_CLASSE_9966_T1:
        c9966 = "Sem Informação"

    return {
        "encontrado_catalogo": bool(cat_hit),
        "nome_oficial": str(cat_hit.get("nome_comercial") or nm).strip(),
        "nro_onu": nro_onu,
        "classe_onu": cls_onu,
        "frases_ghs": ghs,
        "classe_9966": c9966,
    }


@st.dialog("🏢 Cadastrar Nova Empresa no Catálogo")
def _modal_cadastrar_empresa(
    cnpj_init: str = "",
    empresa_init: str = "",
    lic_init: str = "Federal",
    tipologia_init: str = "",
    emails_init: str = "",
):
    st.caption(f"Salva em **`unidades/{uf_ativa}/empresas_catalogo.json`** sem perder os dados da triagem.")
    with st.form("form_modal_nova_empresa", border=False):
        m_emp = st.text_input("Razão Social / Nome da Empresa:*", value=empresa_init)
        mc1, mc2 = st.columns(2)
        m_cnpj = mc1.text_input("CNPJ:*", value=cnpj_init, placeholder="00.000.000/0001-00")
        lic_opts_m = ["Federal", "Estadual", "Municipal"]
        m_lic = mc2.selectbox("Competência Licenciamento:", lic_opts_m, index=lic_opts_m.index(lic_init) if lic_init in lic_opts_m else 0)
        mc3, mc4 = st.columns(2)
        m_tip = mc3.text_input("Tipologia / Origem:", value=tipologia_init, placeholder="Ex.: Ferrovia, Plataforma, Rodovia")
        m_prz = mc4.number_input("Prazo Relatório (dias):", value=30, min_value=1, max_value=180)
        m_emails = st.text_input("E-mails de Contato (separados por ;):", value=emails_init)
        mc5, mc6 = st.columns(2)
        m_lo = mc5.text_input("Nº Licença de Operação (LO):", value="")
        m_plo = mc6.text_input("Processo SEI da LO:", value="")
        m_cond_com = st.text_input("Condicionante de Comunicação (opcional):", value="")
        m_cond_rel = st.text_input("Condicionante de Relatório (opcional):", value="")
        m_resp = st.text_input("Responsável / Contato (opcional):", value="")
        if st.form_submit_button("💾 Salvar Empresa no Catálogo", type="primary", use_container_width=True):
            if not m_emp.strip():
                st.warning("Informe o nome da empresa.")
            else:
                dig_m = "".join(c for c in m_cnpj if c.isdigit())
                ja_ex = any(
                    (dig_m and "".join(c for c in str(x.get("cnpj") or "") if c.isdigit()) == dig_m)
                    or (_normalize_text(x.get("empresa") or "") == _normalize_text(m_emp))
                    for x in (emps_cat_json or [])
                )
                if ja_ex:
                    st.warning("Esta empresa/CNPJ já está cadastrada no catálogo da unidade.")
                else:
                    nova_emp = {
                        "cnpj": m_cnpj.strip(),
                        "empresa": m_emp.strip(),
                        "licenciamento": m_lic,
                        "tipologia": m_tip.strip(),
                        "emails": m_emails.strip(),
                        "nro_lo": m_lo.strip(),
                        "processo_lo": m_plo.strip(),
                        "cond_comunicacao": m_cond_com.strip(),
                        "cond_relatorio": m_cond_rel.strip(),
                        "prazo_relatorio_dias": int(m_prz),
                        "responsavel": m_resp.strip(),
                        "status": "Vigente",
                    }
                    ok_em, msg_em = lib_store.save_unit_empresas_catalogo(
                        uf_ativa, list(emps_cat_json or []) + [nova_emp], email_logado
                    )
                    if ok_em:
                        try:
                            upsert_empresa(nova_emp, DEFAULT_DB_PATH)
                        except Exception:
                            pass
                        _cached_camada_config.clear()
                        st.session_state.pop("_t1_emp_seed", None)
                        for _k_s in [k for k in list(st.session_state.keys()) if k.startswith("_t2_ed_seed_")]:
                            st.session_state.pop(_k_s, None)
                        st.session_state["_sigeac_toast"] = f"Empresa '{m_emp.strip()}' cadastrada no catálogo!"
                        st.rerun()
                    else:
                        st.error(msg_em)


@st.dialog("🧪 Cadastrar Novo Produto no Catálogo")
def _modal_cadastrar_produto(
    nome_init: str = "",
    ambito_init: str = "Offshore / Geral",
    onu_init: str = "",
    classe_onu_init: str = "",
    ghs_init: str = "",
):
    st.caption(f"Salva em **`unidades/{uf_ativa}/produtos_catalogo.json`** e já seleciona o produto na triagem.")
    with st.form("form_modal_novo_produto", border=False):
        qp_nome = st.text_input("Nome Comercial:*", value=nome_init)
        pc1, pc2 = st.columns(2)
        amb_opcs = ["Offshore / Geral", "Terrestre", "Ambos"]
        qp_amb = pc1.selectbox("Âmbito:", amb_opcs, index=amb_opcs.index(ambito_init) if ambito_init in amb_opcs else 0)
        qp_ole = pc2.selectbox("Oleoso / Não Oleoso:", ["Oleoso", "Não Oleoso", "Não se Aplica", "Sem Informação"])
        pc3, pc4 = st.columns(2)
        qp_status = pc3.selectbox("Status Lei 9.966:", ["Provisória", "Definitiva", "Pendente / N/A"])
        qp_cls_def = pc4.selectbox("Classe 9.966 (se Definitiva):", ["", "A", "B", "C", "D", "OS"])
        qp_noc = st.selectbox(
            "Nocividade (Forma Pura / Provisória):",
            [
                "Nociva - Não Bioacumulativa", "Nociva - Bioacumulativa",
                "Não Nociva - Não Bioacumulativa", "Não Nociva - Bioacumulativa",
                "A", "B", "C", "D", "OS", "Não Perigoso", "Inconclusivo", "Sem Informação", "Não se Aplica",
            ],
        )
        pc5, pc6, pc7 = st.columns(3)
        qp_onu = pc5.text_input("Nº ONU (Terrestre):", value=onu_init)
        qp_cls_onu = pc6.text_input("Classe ONU:", value=classe_onu_init)
        qp_ghs = pc7.text_input("Frases GHS:", value=ghs_init)
        qp_fispq = st.text_input("FISPQ / FDS (nº SEI, opcional):", value="")
        qp_obs = st.text_input("Observação / Parecer (opcional):", value="")

        if st.form_submit_button("💾 Salvar Produto no Catálogo", type="primary", use_container_width=True):
            if not qp_nome.strip():
                st.warning("Informe o Nome Comercial.")
            elif any(str(x.get("nome_comercial") or "").strip().lower() == qp_nome.strip().lower() for x in (prods_cat_json or [])):
                st.warning("Já existe um produto com esse nome no catálogo.")
            else:
                cls_efetiva = qp_cls_def if (qp_status == "Definitiva" and qp_cls_def) else qp_noc
                novo_p = {
                    "nome_comercial": qp_nome.strip(),
                    "ambito": qp_amb,
                    "oleoso": qp_ole,
                    "classe_9966": qp_cls_def if qp_status == "Definitiva" else "",
                    "status_9966": qp_status,
                    "nocividade_pura": cls_efetiva,
                    "nocividade_diluida": "",
                    "fispq_sei": qp_fispq.strip(),
                    "data_revisao": "",
                    "laudo_sei": "",
                    "data_laudo": "",
                    "nro_onu": qp_onu.strip(),
                    "classe_onu": qp_cls_onu.strip(),
                    "frases_ghs": qp_ghs.strip(),
                    "observacao": qp_obs.strip(),
                }
                ok_qp, msg_qp = lib_store.save_unit_produtos_catalogo(
                    uf_ativa, list(prods_cat_json or []) + [novo_p], email_logado
                )
                if ok_qp:
                    # Atualiza a linha correspondente na tabela de produtos da triagem
                    if "_t1_prods_df" in st.session_state and isinstance(st.session_state["_t1_prods_df"], pd.DataFrame):
                        df_cur_p = st.session_state["_t1_prods_df"].copy()
                        atualizou = False
                        for i_r in df_cur_p.index:
                            val_r = str(df_cur_p.at[i_r, "produto"] or "").strip()
                            if (nome_init and val_r.lower() == nome_init.strip().lower()) or (not val_r):
                                df_cur_p.at[i_r, "produto"] = qp_nome.strip()
                                df_cur_p.at[i_r, "nro_onu"] = qp_onu.strip()
                                df_cur_p.at[i_r, "classe_onu"] = qp_cls_onu.strip()
                                df_cur_p.at[i_r, "frases_ghs"] = qp_ghs.strip()
                                df_cur_p.at[i_r, "classe_9966"] = cls_efetiva or "Sem Informação"
                                atualizou = True
                                break
                        if not atualizou:
                            df_cur_p = pd.concat([df_cur_p, pd.DataFrame([{
                                "produto": qp_nome.strip(), "quantidade": 0.0, "unidade": "m3",
                                "nro_onu": qp_onu.strip(), "classe_onu": qp_cls_onu.strip(),
                                "frases_ghs": qp_ghs.strip(), "classe_9966": cls_efetiva or "Sem Informação",
                            }])], ignore_index=True)
                        st.session_state["_t1_prods_df"] = df_cur_p.reset_index(drop=True)
                        st.session_state["_t1_prods_prev_names"] = [
                            (str(r.get("produto") or "").strip().lower(), str(r.get("nro_onu") or "").strip())
                            for _, r in st.session_state["_t1_prods_df"].iterrows()
                        ]
                        st.session_state["_t1_prods_ver"] = int(st.session_state.get("_t1_prods_ver", 0)) + 1
                    _cached_camada_config.clear()
                    st.session_state["_sigeac_toast"] = f"Produto '{qp_nome.strip()}' cadastrado no catálogo!"
                    st.rerun()
                else:
                    st.error(msg_qp)


# ------------------------------------------------------------------
# 3. ABAS PRINCIPAIS
# ------------------------------------------------------------------
tab1, tab_meus, tab2, tab3, tab4, tab5, tab6 = st.tabs([
    "1. Triagem & ZIP SEI",
    "👤 Meus Processos",
    "2. Andamento & Edição",
    "3. Minutas SEI & Copilot",
    "4. Laudo Modular (Offshore)",
    "5. KPIs, SLA, Mapa & Metas",
    "6. Biblioteca & Catálogos",
])

# === TAB 1: TRIAGEM & INGESTÃO ZIP/PDF DO SEI ===
with tab1:
    st.subheader(f"Ingestão do Processo SEI e Triagem de Risco — {sigla_unid}")
    uploaded = st.file_uploader(
        "Arraste o arquivo ZIP (botão verde no SEI) ou o PDF completo do processo",
        type=["zip", "pdf"],
    )
    if uploaded is not None and st.session_state.get("_last_file") != uploaded.name:
        with st.spinner("Extraindo metadados, histórico SEI e executando auditoria automática..."):
            st.session_state["parsed_sei"] = parse_sei_bundle(uploaded.read(), uploaded.name, jurisdicoes_uf=jurs_json, uf_acidente=uf_ativa)
            st.session_state["_last_file"] = uploaded.name
            st.session_state.pop("last_saved_id", None)

    parsed = st.session_state.get("parsed_sei", {})
    if parsed.get("alertas_auditoria"):
        st.warning("**Alertas de Auditoria Automática nos Autos:**\n" + "\n".join(f"- {a}" for a in parsed["alertas_auditoria"]))

    col_a, col_b, col_c = st.columns(3)
    with col_a:
        processo_sei = st.text_input("Processo SEI (Origem)", value=parsed.get("processo_sei", ""))
        nro_siema = st.text_input("Nº SIEMA (ou 'Siema fora do ar')", value=parsed.get("nro_siema", ""))
        validacao = st.selectbox("Validação SIEMA", ["Validado", "Não Validado"], index=0 if parsed.get("validacao", "Validado") == "Validado" else 1)
        cadinc = st.text_input("CADINC (Petrobras)", value=parsed.get("cadinc", ""))
        data_incidente = st.text_input("Data do Incidente (DD/MM/AAAA)", value=parsed.get("data_incidente", ""))

    with col_b:
        todas_origens = sorted(set(list(ORIGENS_MARINHAS | ORIGENS_TERRESTRES) + (vocab_json.get("origens") or [])))
        orig_def = parsed.get("origem", "Ferrovia")
        origem = st.selectbox("Origem do Acidente", todas_origens, index=todas_origens.index(orig_def) if orig_def in todas_origens else 0)

        # Sincronização bidirecional Empresa (lista pesquisável) <-> CNPJ
        t1_emp_seed = f"{uploaded.name if uploaded else ''}|{parsed.get('cnpj','')}|{parsed.get('empresa','')}"
        if st.session_state.get("_t1_emp_seed") != t1_emp_seed:
            c_init = str(parsed.get("cnpj") or "").strip()
            e_init = str(parsed.get("empresa") or "").strip()
            hit_init = _lookup_empresa_unificado(c_init, e_init, emps_cat_json, lics_nac)
            if hit_init and str(hit_init.get("empresa") or "").strip() in emp_by_name_unif:
                st.session_state["t1_emp_sel"] = str(hit_init["empresa"]).strip()
                st.session_state["t1_emp_txt"] = ""
                st.session_state["t1_cnpj"] = str(hit_init.get("cnpj") or c_init).strip()
            elif e_init:
                st.session_state["t1_emp_sel"] = _EMP_OUTRA_OPC
                st.session_state["t1_emp_txt"] = e_init
                st.session_state["t1_cnpj"] = c_init
            else:
                st.session_state["t1_emp_sel"] = ""
                st.session_state["t1_emp_txt"] = ""
                st.session_state["t1_cnpj"] = c_init
            lic_init_v = (hit_init.get("licenciamento") if (hit_init and hit_init.get("licenciamento") in {"Federal", "Estadual", "Municipal"}) else parsed.get("licenciamento", "Federal"))
            st.session_state["t1_lic"] = lic_init_v if lic_init_v in {"Federal", "Estadual", "Municipal"} else "Federal"
            st.session_state["_t1_emp_seed"] = t1_emp_seed

        if st.session_state.get("t1_emp_sel") not in opcs_empresas_unif:
            st.session_state["t1_emp_sel"] = ""

        emp_sel_t1 = st.selectbox(
            "Empresa (lista pesquisável — preenche CNPJ):",
            opcs_empresas_unif,
            key="t1_emp_sel",
            on_change=_sync_empresa_para_cnpj,
            args=("t1", emp_by_name_unif),
        )
        if emp_sel_t1 == _EMP_OUTRA_OPC:
            empresa = st.text_input("Nome da Empresa (não cadastrada):", key="t1_emp_txt")
        else:
            empresa = emp_sel_t1

        cnpj = st.text_input(
            "CNPJ da Concessionária / Licenciada (preenche Empresa):",
            key="t1_cnpj",
            on_change=_sync_cnpj_para_empresa,
            args=("t1", emps_cat_json, lics_nac, emp_by_name_unif),
        )
        emp_db = _lookup_empresa_unificado(cnpj, empresa, emps_cat_json, lics_nac)

        lic_opts = ["Federal", "Estadual", "Municipal"]
        if st.session_state.get("t1_lic") not in lic_opts:
            st.session_state["t1_lic"] = "Federal"
        licenciamento = st.selectbox("Competência Licenciamento", lic_opts, key="t1_lic")
        municipio = st.text_input("Município (Terrestre/Porto)", value=parsed.get("municipio", ""))

    with col_c:
        jur_auto = _lookup_jurisdicao_unificado(municipio, jurs_json) if municipio else (
            (unit_cfg.get("jurisdicoes_sede") or [""])[0].title() if origem in ORIGENS_MARINHAS else ""
        )
        jurisdicao = st.text_input("Jurisdição (UT / Supes)", value=jur_auto)
        localidade = st.text_input("Localidade (Km / Trecho / Porto)", value=parsed.get("localidade", ""))
        lat_dec = st.number_input("Latitude (SIRGAS2000)", value=float(parsed.get("lat_dec") or 0.0), format="%.6f")
        lon_dec = st.number_input("Longitude (SIRGAS2000)", value=float(parsed.get("lon_dec") or 0.0), format="%.6f")

        geo_mar = analisar_ponto_marinho(lat_dec, lon_dec) if (origem in ORIGENS_MARINHAS and (lat_dec != 0.0 or lon_dec != 0.0)) else {"ok": False}
        bacias_opts = [""] + (vocab_json.get("bacias") or ["Bacia de Santos", "Bacia de Campos", "Outras Bacias"])
        for extra_b in ["Bacia do Espírito Santo", "Bacia Potiguar", "Margem Equatorial", "Bacia de Sergipe-Alagoas", "Bacia de Pelotas"]:
            if extra_b not in bacias_opts:
                bacias_opts.append(extra_b)
        bacia_geo = str(geo_mar.get("bacia") or "").strip() if geo_mar.get("ok") else ""
        bacia_txt = str(parsed.get("bacia") or "").strip()
        bacia_def = bacia_geo or bacia_txt or ((unit_cfg.get("bacias_jurisdicao") or [""])[0] if origem in ORIGENS_MARINHAS else "")
        if bacia_def and bacia_def not in bacias_opts:
            bacias_opts.append(bacia_def)
        b_idx = bacias_opts.index(bacia_def) if bacia_def in bacias_opts else (1 if origem in ORIGENS_MARINHAS else 0)
        bacia = st.selectbox("Bacia Sedimentar (Offshore)", bacias_opts, index=b_idx)

    if emp_db and emp_db.get("nro_lo"):
        st.info(f"**Licença no catálogo:** `{emp_db['nro_lo']}` | **Relatório:** {emp_db.get('cond_relatorio', '-')}")
    elif emp_db:
        st.caption(f"✅ Empresa localizada no catálogo ({emp_db.get('_fonte_empresa', 'base')}): **{emp_db.get('empresa', empresa)}**")
    elif (cnpj.strip() or empresa.strip()) and perms["criar_triagem"]:
        ce_msg, ce_btn = st.columns([3, 1.4])
        ce_msg.warning(f"⚠️ Empresa **`{empresa.strip() or cnpj.strip()}`** ainda não está cadastrada no banco de dados.")
        if ce_btn.button("🏢 Cadastrar Empresa", type="secondary", use_container_width=True, key="btn_open_modal_emp"):
            _modal_cadastrar_empresa(
                cnpj_init=cnpj.strip(),
                empresa_init=empresa.strip(),
                lic_init=licenciamento,
                tipologia_init=origem,
                emails_init="; ".join(parsed.get("emails_encontrados", [])),
            )
    bacias_uf = [b.lower() for b in (unit_cfg.get("bacias_jurisdicao") or [])]
    if origem in ORIGENS_MARINHAS and bacia and bacias_uf and (bacia.lower() not in bacias_uf):
        uf_def_msg = f" (costa defrontante: {geo_mar.get('mun_costa')})" if geo_mar.get("ok") and geo_mar.get("mun_costa") else ""
        st.warning(f"⚠️ **Alerta de Circunscrição:** incidente localizado em **{bacia}**{uf_def_msg}, fora das bacias configuradas para **{sigla_unid}** (`{', '.join(unit_cfg.get('bacias_jurisdicao') or [])}`). Confirme se o processo pertence à sua unidade.")

    procs_cons = set(unit_cfg.get("processos_consolidados_ids") or [])
    if processo_sei or nro_siema:
        dups = check_duplicate_in_df(df_incidentes_vivo, nro_siema, processo_sei, processos_consolidados=procs_cons)
        if dups:
            st.error(f"**Processo já cadastrado ({len(dups)} registro(s)):** " + ", ".join(f"{d['id_incidente']} ({d['processo_tramitacao_sei']})" for d in dups[:5]))
            dup_id0 = str(dups[0]["id_incidente"])
            hit_dup = df_incidentes_vivo[df_incidentes_vivo["id_incidente"].astype(str) == dup_id0]
            if not hit_dup.empty and parsed:
                diffs_t1 = comparar_com_registro_existente(parsed, hit_dup.iloc[0].to_dict())
                with st.expander(f"🔄 Ver alterações nos autos em relação a {dup_id0} ({len(diffs_t1)} diferença(s))", expanded=bool(diffs_t1)):
                    if diffs_t1:
                        st.dataframe(pd.DataFrame(diffs_t1)[["rotulo", "valor_base", "valor_autos", "tipo"]].rename(columns={"rotulo": "Campo", "valor_base": "Na Base Atual", "valor_autos": "Nos Autos (ZIP)", "tipo": "Tipo"}), use_container_width=True, hide_index=True)
                    else:
                        st.info("Nenhuma divergência de dados detectada entre o ZIP e o registro atual.")
                    if st.button(f"✏️ Abrir {dup_id0} na Aba 2 (Andamento & Edição)", key="btn_t1_goto_t2"):
                        st.session_state["selected_inc_id_edit"] = dup_id0
                        st.session_state["_sigeac_toast"] = f"Incidente {dup_id0} selecionado na Aba 2!"
                        st.rerun()

    ev_t1 = parsed.get("evolucao") or {}
    if ev_t1.get("retificacoes") or ev_t1.get("proximos_encaminhamentos"):
        with st.expander("🧭 Evolução dos Autos & Sugestão de Próximos Encaminhamentos", expanded=bool(ev_t1.get("retificacoes"))):
            for rt_m in ev_t1.get("retificacoes", []):
                st.warning(f"📌 {rt_m}")
            rem_s = f"SEI `{ev_t1['sei_1a_remessa']}` ({ev_t1.get('data_1a_remessa') or '-'})" if ev_t1.get("sei_1a_remessa") else "—"
            dil_s = f"**{ev_t1.get('tipo_1a_diligencia') or 'Ato'}** SEI `{ev_t1['sei_1a_diligencia']}` ({ev_t1.get('data_1a_diligencia') or '-'})" if ev_t1.get("sei_1a_diligencia") else "*Pendente (sem ato do Nupaem/UT)*"
            st.caption(f"📨 **1ª Remessa (Ceneac → UF):** {rem_s}  |  📌 **1ª Diligência:** {dil_s}")
            ult_t1 = ev_t1.get("ultimo_tramite") or {}
            if ult_t1.get("sei"):
                st.caption(f"Último despacho nos autos: **SEI {ult_t1['sei']}** ({ult_t1.get('data') or '-'}) · De: **{ult_t1.get('de') or '-'}** → Para: **{ult_t1.get('para') or '-'}**")
            for px_m in ev_t1.get("proximos_encaminhamentos", []):
                st.info(px_m)

    st.markdown("---")
    onu_table = load_onu_table()
    # Mapa de busca rápida no catálogo de produtos (produtos_catalogo.json da UF)
    prods_cat_map = {
        str(p.get("nome_comercial") or "").strip().lower(): p
        for p in (prods_cat_json or [])
        if str(p.get("nome_comercial") or "").strip()
    }
    nomes_prods_cat = sorted([str(p.get("nome_comercial") or "").strip() for p in (prods_cat_json or []) if str(p.get("nome_comercial") or "").strip()])

    # Cabeçalho da seção de múltiplos produtos + Janela Modal de Cadastro Rápido
    cp_lbl, cp_btn_emp, cp_btn_prd = st.columns([2.6, 1.1, 1.3])
    cp_lbl.markdown("#### Produtos Envolvidos *(escolha no catálogo ou cadastre novo)*")
    if perms["criar_triagem"] and cp_btn_emp.button("🏢 Nova Empresa", use_container_width=True, key="btn_hdr_nova_emp"):
        _modal_cadastrar_empresa(
            cnpj_init=cnpj.strip(),
            empresa_init=empresa.strip(),
            lic_init=licenciamento,
            tipologia_init=origem,
            emails_init="; ".join(parsed.get("emails_encontrados", [])),
        )
    if perms["criar_triagem"] and cp_btn_prd.button("🧪 Novo Produto", use_container_width=True, key="btn_hdr_novo_prd"):
        _modal_cadastrar_produto(
            nome_init="",
            ambito_init=("Offshore / Geral" if origem in ORIGENS_MARINHAS else "Terrestre"),
            onu_init=str(parsed.get("nro_onu") or ""),
        )

    # Inicializa tabela dinâmica de produtos (suporta 1..N produtos)
    parsed_key_p = f"{uploaded.name if uploaded else ''}|{parsed.get('produto_raw','')}|{parsed.get('nro_onu','')}|{parsed.get('quantidade','')}"
    if st.session_state.get("_t1_prod_seed") != parsed_key_p:
        p_raw_init = str(parsed.get("produto_raw") or "").strip()
        atr_init = _atributos_risco_catalogo(p_raw_init, prods_cat_map, onu_table, onu_fallback=str(parsed.get("nro_onu") or ""))
        st.session_state["_t1_prods_df"] = pd.DataFrame([{
            "produto": atr_init["nome_oficial"],
            "quantidade": float(parsed.get("quantidade") or 0.0),
            "unidade": parsed.get("unidade", "m3") if parsed.get("unidade") in ["m3", "t", "unidade"] else "m3",
            "nro_onu": atr_init["nro_onu"],
            "classe_onu": atr_init["classe_onu"],
            "frases_ghs": atr_init["frases_ghs"],
            "classe_9966": atr_init["classe_9966"],
        }])
        st.session_state["_t1_prods_prev_names"] = [(atr_init["nome_oficial"].lower(), atr_init["nro_onu"])]
        st.session_state["_t1_prods_ver"] = int(st.session_state.get("_t1_prods_ver", 0)) + 1
        st.session_state["_t1_prod_seed"] = parsed_key_p

    # Monta opções do seletor de produtos (catálogo da UF + eventual produto extraído do ZIP ainda não cadastrado)
    extras_na_tabela = [
        str(x).strip()
        for x in st.session_state["_t1_prods_df"]["produto"].fillna("").tolist()
        if str(x).strip()
    ]
    opcs_prods_select = sorted(set(nomes_prods_cat + extras_na_tabela))

    st.caption("Selecione um produto já cadastrado no catálogo para preencher automaticamente seus **atributos de risco** (Nº ONU, Classe ONU, GHS e Classe 9.966). Use **➕** para múltiplos produtos.")
    ed_ver_p = int(st.session_state.get("_t1_prods_ver", 0))
    df_prods_ed = st.data_editor(
        st.session_state["_t1_prods_df"],
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        key=f"editor_prods_t1_{ed_ver_p}",
        column_config={
            "produto": st.column_config.SelectboxColumn(
                "Produto / Substância (Catálogo)",
                options=opcs_prods_select,
                width="large",
            ),
            "quantidade": st.column_config.NumberColumn("Qtd.", min_value=0.0, format="%.4f", width="small"),
            "unidade": st.column_config.SelectboxColumn("Unid.", options=["m3", "t", "unidade"], default="m3", width="small"),
            "nro_onu": st.column_config.TextColumn("Nº ONU", width="small"),
            "classe_onu": st.column_config.TextColumn("Classe ONU", width="small"),
            "frases_ghs": st.column_config.TextColumn("Frases GHS", width="medium"),
            "classe_9966": st.column_config.SelectboxColumn(
                "Classe 9.966 / Provisória",
                options=_OPCS_CLASSE_9966_T1,
                default="Sem Informação",
                width="medium",
            ),
        },
    )

    # Auto-preenche atributos de risco na tabela sempre que o usuário selecionar/trocar um produto do catálogo ou digitar um Nº ONU
    prev_pairs = list(st.session_state.get("_t1_prods_prev_names") or [])
    df_sync = df_prods_ed.reset_index(drop=True).copy()
    precisa_rerun_prod = False

    if len(df_sync) >= len(prev_pairs):
        for i_row in range(len(df_sync)):
            nm_cur = str(df_sync.at[i_row, "produto"] or "").strip()
            on_cur = str(df_sync.at[i_row, "nro_onu"] or "").strip()
            prev_nm, prev_on = prev_pairs[i_row] if i_row < len(prev_pairs) else ("", "")

            if nm_cur and nm_cur.lower() != prev_nm:
                atr = _atributos_risco_catalogo(nm_cur, prods_cat_map, onu_table)
                if atr["encontrado_catalogo"]:
                    df_sync.at[i_row, "produto"] = atr["nome_oficial"]
                    df_sync.at[i_row, "nro_onu"] = atr["nro_onu"]
                    df_sync.at[i_row, "classe_onu"] = atr["classe_onu"]
                    df_sync.at[i_row, "frases_ghs"] = atr["frases_ghs"]
                    df_sync.at[i_row, "classe_9966"] = atr["classe_9966"]
                    precisa_rerun_prod = True
            elif on_cur and on_cur != prev_on and on_cur in onu_table:
                o_h = onu_table[on_cur]
                df_sync.at[i_row, "classe_onu"] = str(o_h.get("classe_onu") or "")
                df_sync.at[i_row, "frases_ghs"] = str(o_h.get("frases_ghs") or "")
                precisa_rerun_prod = True

    novos_pairs = [
        (str(r.get("produto") or "").strip().lower(), str(r.get("nro_onu") or "").strip())
        for _, r in df_sync.iterrows()
    ]
    st.session_state["_t1_prods_prev_names"] = novos_pairs
    if precisa_rerun_prod:
        st.session_state["_t1_prods_df"] = df_sync
        st.session_state["_t1_prods_ver"] = ed_ver_p + 1
        st.rerun()

    # Detecta produtos extraídos/digitados que ainda não existem no catálogo da UF e oferece abertura imediata da janela de cadastro
    prods_nao_cadastrados = []
    for _, rp_chk in df_prods_ed.iterrows():
        nm_chk = str(rp_chk.get("produto") or "").strip()
        if nm_chk and nm_chk.lower() not in prods_cat_map:
            prods_nao_cadastrados.append(rp_chk.to_dict())
    if prods_nao_cadastrados and perms["criar_triagem"]:
        p0_nc = prods_nao_cadastrados[0]
        nm0_nc = str(p0_nc.get("produto") or "").strip()
        cp_al, cp_bt = st.columns([3, 1.4])
        nomes_nc_str = ", ".join(f"**{str(x.get('produto')).strip()}**" for x in prods_nao_cadastrados[:3])
        cp_al.warning(f"⚠️ Produto ainda não cadastrado no catálogo: {nomes_nc_str}.")
        if cp_bt.button(f"🧪 Cadastrar '{nm0_nc[:22]}'", type="secondary", use_container_width=True, key="btn_open_modal_prd_nc"):
            _modal_cadastrar_produto(
                nome_init=nm0_nc,
                ambito_init=("Offshore / Geral" if origem in ORIGENS_MARINHAS else "Terrestre"),
                onu_init=str(p0_nc.get("nro_onu") or ""),
                classe_onu_init=str(p0_nc.get("classe_onu") or ""),
                ghs_init=str(p0_nc.get("frases_ghs") or ""),
            )

    # Enriquece automaticamente linhas cujo produto ou ONU existam nos catálogos
    lista_prods_triagem = []
    for _, rp in df_prods_ed.iterrows():
        nm = str(rp.get("produto") or "").strip()
        on = str(rp.get("nro_onu") or "").strip()
        cat_hit = prods_cat_map.get(nm.lower(), {})
        onu_hit = onu_table.get(on, {})
        c9966_v = str(rp.get("classe_9966") or "").strip()
        if (not c9966_v or c9966_v == "Sem Informação") and cat_hit:
            c9966_v = str(cat_hit.get("classe_9966") or cat_hit.get("nocividade_pura") or "Sem Informação")
        lista_prods_triagem.append({
            "produto": nm,
            "quantidade": float(pd.to_numeric(rp.get("quantidade"), errors="coerce") or 0.0),
            "unidade": str(rp.get("unidade") or "m3").strip(),
            "nro_onu": on or str(cat_hit.get("nro_onu") or ""),
            "classe_onu": str(rp.get("classe_onu") or onu_hit.get("classe_onu") or cat_hit.get("classe_onu") or ""),
            "frases_ghs": str(rp.get("frases_ghs") or onu_hit.get("frases_ghs") or cat_hit.get("frases_ghs") or ""),
            "classe_9966": c9966_v or "Sem Informação",
            "status_9966": str(cat_hit.get("status_9966") or ""),
        })

    # Campos complementares de ambiente e agravantes
    c2, c3, c4 = st.columns(3)
    with c2:
        amb_base = vocab_json.get("ambientes") or ["Solo", "Rio/córrego", "Mar", "Nenhum", "Atmosfera", "Lago", "Praia", "Fauna", "Flora", "Unidade de Conservação Federal", "Unidade de Conservação Estadual/Municipal", "Outro(s)"]
        amb_def = parsed.get("ambiente_sensivel", "Solo")
        ambiente_sensivel = st.selectbox("Ambiente Sensível Afetado", amb_base, index=amb_base.index(amb_def) if amb_def in amb_base else 0)
        if origem in ORIGENS_MARINHAS:
            prof_opts = vocab_json.get("faixas_profundidade") or ["0-500", "501 - 1000", "1001 - 1500", "1501 - 2000", "2001 - 2500", "Sem Informação"]
            profundidade = st.selectbox("Profundidade (m)", prof_opts)
            dist_auto = float(geo_mar["dist_costa_km"]) if (geo_mar.get("ok") and geo_mar.get("dist_costa_km") is not None) else 100.0
            dist_costa_km = st.number_input("Distância da Costa (km)", value=dist_auto, min_value=0.0)
            if geo_mar.get("ok"):
                st.caption(f"⚓ **ProMar:** {geo_mar['dist_costa_km']} km de **{geo_mar['mun_costa']}** · Bacia: **{geo_mar['bacia'] or 'Fora de bacia'}**")
            geo_nivel, contido_impermeavel, cetesb_atuou = 1, False, False
        else:
            profundidade, dist_costa_km = "0-500", None
            geo_terr = {"ok": False}
            if (lat_dec != 0.0 or lon_dec != 0.0) and vp_ativo:
                with st.spinner("Consultando camadas ViaPrev (bbox sob demanda)..."):
                    geo_terr = _cached_geo_terrestre(
                        round(float(lat_dec), 5),
                        round(float(lon_dec), 5),
                        uf_ativa,
                        viaprev_cfg["github_base_url"],
                        viaprev_cfg["github_token"],
                    )
            geo_default = int(geo_terr["geo_nivel"]) if geo_terr.get("ok") else 1
            sld_key = f"geo_sld_{round(float(lat_dec), 4)}_{round(float(lon_dec), 4)}_{geo_default}"
            geo_nivel = st.select_slider("Sensibilidade Geo (ViaPrev — 0 a 4)", options=[0, 1, 2, 3, 4], value=geo_default, key=sld_key)
            if geo_terr.get("ok"):
                st.caption(f"🚊 **ViaPrev (Nível {geo_terr['geo_nivel']}):** {geo_terr['resumo']}")
                with st.expander("Detalhes espaciais ViaPrev"):
                    for j_vp in geo_terr.get("justificativas", []):
                        st.write(f"- {j_vp}")
                    if geo_terr.get("telemetria"):
                        st.dataframe(pd.DataFrame(geo_terr["telemetria"]), use_container_width=True, hide_index=True)
            elif vp_ativo and (lat_dec != 0.0 or lon_dec != 0.0) and geo_terr.get("erro"):
                st.caption(f"⚠️ ViaPrev: {geo_terr['erro']}")
            if viaprev_cfg.get("app_url"):
                st.link_button("🚊 Abrir ViaPrev (Planejar Vistoria)", viaprev_cfg["app_url"], use_container_width=True)
            contido_impermeavel = st.checkbox("Contido em asfalto/canaleta impermeável", value=(ambiente_sensivel == "Nenhum"))
            cetesb_atuou = st.checkbox(f"{unit_cfg.get('oema_sigla', 'OEMA')} atuou no local (Redutor -1 pt em Rodovias)", value=False)
    with c3:
        explosao_incendio = st.checkbox("Explosão / Incêndio", value=bool(parsed.get("sinal_explosao_incendio")))
        sinal_vandalismo = st.checkbox("Causa: Vandalismo / Furto", value=bool(parsed.get("sinal_vandalismo")))
        sinal_exsudacao = st.checkbox("Sinal de Exsudação em Poço", value=bool(parsed.get("sinal_exsudacao")))
        sinal_mancha_orfa = st.checkbox("Mancha Órfã / Feição Suspeita", value=bool(parsed.get("sinal_mancha_orfa")))
        sinal_fauna_oleada = st.checkbox("Fauna Oleada (Simba)", value=bool(parsed.get("sinal_fauna_oleada")))
    with c4:
        reincidencia_5km = st.checkbox("Reincidência (< 5 km / 24m)", value=False)
        atraso_24h = st.checkbox("Atraso > 24h na comunicação", value=False)
        omissao_recusa = st.checkbox("Omissão / Recusa de contenção", value=False)
        obito_evac = st.checkbox("Óbito / Evacuação / Abastecimento", value=False)

    # Resumo de produtos múltiplos para observacoes (zero alteração de schema no SharePoint)
    prods_validos = [p for p in lista_prods_triagem if p.get("produto")]
    obs_multi_prod = ""
    if len(prods_validos) > 1:
        obs_multi_prod = "Produtos envolvidos: " + " | ".join(
            f"{p['produto']} ({p['quantidade']} {p['unidade']}, {p['classe_9966']})"
            for p in prods_validos
        )

    p_first = prods_validos[0] if prods_validos else (lista_prods_triagem[0] if lista_prods_triagem else {})
    produto_nome = str(p_first.get("produto") or "")
    nro_onu = str(p_first.get("nro_onu") or "")
    classe_onu = str(p_first.get("classe_onu") or "")
    frases_ghs = str(p_first.get("frases_ghs") or "")
    classe_9966 = str(p_first.get("classe_9966") or "Sem Informação")
    quantidade = float(p_first.get("quantidade") or 0.0)
    unidade = str(p_first.get("unidade") or "m3")

    inc_payload = {
        "uf_unidade": uf_ativa,
        "processo_origem_sei": processo_sei,
        "processo_tramitacao_sei": processo_sei,
        "nro_siema": nro_siema or "Siema fora do ar",
        "validacao": validacao,
        "cadinc": cadinc,
        "origem": origem,
        "licenciamento": licenciamento,
        "empresa": empresa,
        "cnpj": cnpj,
        "municipio": municipio,
        "jurisdicao": jurisdicao,
        "localidade": localidade,
        "lat_dec": lat_dec,
        "lon_dec": lon_dec,
        "bacia": bacia,
        "produto_harmonizado": produto_nome,
        "residuo_potencial": produto_nome,
        "nro_onu": nro_onu,
        "classe_onu": classe_onu,
        "frases_ghs": frases_ghs,
        "classe_perigo_9966": classe_9966,
        "quantidade": quantidade,
        "unidade": unidade,
        "profundidade": profundidade,
        "mun_costa": (geo_mar.get("mun_costa", "") if geo_mar.get("ok") else ""),
        "dist_costa_km": dist_costa_km,
        "campo_bloco": parsed.get("campo_bloco", ""),
        "instalacao": parsed.get("instalacao", ""),
        "ambiente_sensivel": ambiente_sensivel,
        "contido_impermeavel": contido_impermeavel,
        "geo_nivel": geo_nivel,
        "reincidencia_5km": reincidencia_5km,
        "atraso_comunicacao_24h": atraso_24h,
        "omissao_ou_recusa": omissao_recusa,
        "explosao_incendio": explosao_incendio,
        "obito_evacuacao_abastecimento": obito_evac,
        "cetesb_atuou": int(cetesb_atuou),
        "sinal_vandalismo": sinal_vandalismo,
        "sinal_exsudacao": sinal_exsudacao,
        "sinal_mancha_orfa": sinal_mancha_orfa,
        "sinal_fauna_oleada": sinal_fauna_oleada,
        "sinal_agua_oleosa": bool(parsed.get("sinal_agua_oleosa")),
        "data_incidente": data_incidente,
        "observacoes": obs_multi_prod,
        "emails_empresa": (emp_db["emails"] if emp_db and emp_db.get("emails") else "; ".join(parsed.get("emails_encontrados", []))),
        "nro_lo": (emp_db.get("nro_lo", "") if emp_db else ""),
        "cond_relatorio_lo": (emp_db.get("cond_relatorio", "") if emp_db else ""),
    }

    risk_res, pior_prod = evaluate_risk_multi(inc_payload, prods_validos or lista_prods_triagem)
    if pior_prod and pior_prod.get("produto"):
        inc_payload["produto_harmonizado"] = str(pior_prod["produto"])
        inc_payload["residuo_potencial"] = str(pior_prod["produto"])
        inc_payload["nro_onu"] = str(pior_prod.get("nro_onu") or "")
        inc_payload["classe_onu"] = str(pior_prod.get("classe_onu") or "")
        inc_payload["frases_ghs"] = str(pior_prod.get("frases_ghs") or "")
        inc_payload["classe_perigo_9966"] = str(pior_prod.get("classe_9966") or "")
        inc_payload["quantidade"] = float(pior_prod.get("quantidade") or 0.0)
        inc_payload["unidade"] = str(pior_prod.get("unidade") or "m3")
    fluxo_res = route_incident(inc_payload, risk_res, unit_cfg=unit_cfg, fluxos_cfg=fluxos_cfg)
    if fluxo_res.get("processo_consolidado"):
        inc_payload["processo_tramitacao_sei"] = fluxo_res["processo_consolidado"]
    if fluxo_res.get("emails_override"):
        inc_payload["emails_empresa"] = fluxo_res["emails_override"]

    inc_payload["motor_risco"] = risk_res["motor"]
    inc_payload["score_risco"] = risk_res["score"]
    inc_payload["nivel_risco"] = risk_res["nivel_risco"]
    inc_payload["prioridade"] = risk_res["prioridade"]
    inc_payload["fluxo_id"] = fluxo_res["fluxo_id"]
    inc_payload["servidor_responsavel"] = fluxo_res["atribuicao_sugerida"]
    if fluxo_res.get("estado_forcado"):
        inc_payload["estado_investigacao"] = fluxo_res["estado_forcado"]

    st.session_state["current_inc"] = inc_payload
    st.session_state["current_risk"] = risk_res
    st.session_state["current_fluxo"] = fluxo_res
    st.session_state["current_emp"] = emp_db or {}

    st.markdown("---")
    r1, r2, r3 = st.columns([1.2, 1.5, 1.3])
    with r1:
        st.metric("Classificação de Risco", risk_res["nivel_risco"], delta=f"Score: {risk_res['score']} ({risk_res['motor']})")
        if risk_res["gatilhos"]:
            st.error("**Gatilho(s) Direto(s):**\n" + "\n".join(f"• {g}" for g in risk_res["gatilhos"]))
        with st.expander("Memória de Cálculo"):
            for j in risk_res["justificativas"]:
                st.write(f"- {j}")
    with r2:
        if fluxo_res.get("modo_livre"):
            st.info(f"**{fluxo_res['fluxo_nome']}**")
        else:
            st.success(f"**{fluxo_res['fluxo_nome']}**")
        if fluxo_res["marcadores_sei"]:
            st.write("**Marcadores SEI:** " + " | ".join(f"`{m}`" for m in fluxo_res["marcadores_sei"]))
        st.write(f"**Atribuição:** {fluxo_res['atribuicao_sugerida']} | **Bloco:** {fluxo_res['bloco_assinatura']}")
        for idx, ac in enumerate(fluxo_res["acoes"], 1):
            st.write(f"{idx}. {ac}")
    with r3:
        existing_ids = df_incidentes_vivo["id_incidente"].dropna().astype(str).tolist() if (not df_incidentes_vivo.empty and "id_incidente" in df_incidentes_vivo.columns) else []
        prox_id = st.session_state.get("last_saved_id") or generate_next_id(DEFAULT_DB_PATH, prefixo_id=prefixo_id, existing_ids=existing_ids)
        inc_para_pa = dict(inc_payload)
        inc_para_pa["id_incidente"] = prox_id
        if re.match(r"^\d{2}/\d{2}/\d{4}$", str(inc_para_pa.get("data_incidente", ""))):
            d, m, y = inc_para_pa["data_incidente"].split("/")
            inc_para_pa["data_incidente"] = f"{y}-{m}-{d}"

        # Aproveita marcos temporais e docs SEI já detectados na evolução dos autos
        inc_para_pa["data_1a_remessa"] = ev_t1.get("data_1a_remessa") or date.today().isoformat()
        for k_ev in (
            "sei_1a_diligencia", "data_1a_diligencia",
            "sei_relatorio_empresa", "data_relatorio_recebido",
            "sei_vistoria", "sei_doc_final", "data_doc_final", "tipo_doc_final", "autor_doc_final", "unidade_doc_final", "data_arquivamento",
        ):
            if ev_t1.get(k_ev) and not inc_para_pa.get(k_ev):
                inc_para_pa[k_ev] = ev_t1[k_ev]

        st.markdown("#### Gravação do Registro")
        est_sug_t1 = (
            ev_t1.get("estado_sugerido")
            or fluxo_res.get("estado_forcado")
            or inc_para_pa.get("estado_investigacao")
            or "1.Investigação Não Iniciada"
        )
        if est_sug_t1 not in ESTADOS_INVESTIGACAO:
            est_sug_t1 = "1.Investigação Não Iniciada"

        if perfil_usuario == "Apoio / Terceirizado":
            opcs_est_t1 = [e for e in ESTADOS_INVESTIGACAO if e not in {"4.Instruído", "5.Arquivado"}]
            if est_sug_t1 not in opcs_est_t1:
                est_sug_t1 = "0.Aguardando Revisão"
        else:
            opcs_est_t1 = list(ESTADOS_INVESTIGACAO)

        seed_est_t1 = f"t1_est_{uploaded.name if uploaded else 'manual'}_{est_sug_t1}"
        estado_t1_sel = st.selectbox(
            "Estado da Tramitação (sugerido — editável):",
            opcs_est_t1,
            index=opcs_est_t1.index(est_sug_t1),
            key=seed_est_t1,
        )
        inc_para_pa["estado_investigacao"] = estado_t1_sel
        pa_payload = build_power_automate_payload(
            inc_para_pa, fluxo_res, DEFAULT_DB_PATH,
            prefixo_id=prefixo_id, existing_ids=existing_ids, forcar_estado=True,
        )

        if not perms["criar_triagem"]:
            st.info("👁️ Perfil **Visualização** não pode gravar novos registros.")
        else:
            enviar_revisao = False
            if perfil_usuario == "Apoio / Terceirizado":
                enviar_revisao = st.checkbox("Enviar como '0.Aguardando Revisão' (quarentena)", value=(estado_t1_sel == "0.Aguardando Revisão"))
            lbl_btn = "☁️ Salvar no SharePoint (SIGEAC_Incidentes)" if usar_sp_inc else "💾 Salvar no Banco Local (SQLite)"
            if st.button(lbl_btn, type="primary", use_container_width=True, key="btn_save_inc"):
                if not permitir_acao_sem_duplo_clique(st.session_state, "save_inc", 4.0):
                    st.warning("Aguarde alguns segundos antes de clicar novamente.")
                else:
                    if enviar_revisao:
                        inc_para_pa["estado_investigacao"] = "0.Aguardando Revisão"
                        pa_payload["incidente"]["EstadoInvestigacao"] = "0.Aguardando Revisão"
                    if usar_sp_inc:
                        ok_sp, msg_sp = upsert_incidente_sp(creds["url_incidentes"], creds["webhook_key"], pa_payload)
                        if ok_sp:
                            st.session_state["df_incidentes_sp"] = aplicar_delta_local_df(
                                df_incidentes_vivo, prox_id, {**inc_para_pa, "estado_investigacao": pa_payload["incidente"]["EstadoInvestigacao"]}
                            )
                            st.session_state["last_saved_id"] = prox_id
                            st.session_state["_sigeac_toast"] = f"Incidente {prox_id} gravado no SharePoint ({msg_sp})!"
                            st.rerun()
                        else:
                            st.error(f"Falha ao gravar no SharePoint: {msg_sp}")
                    else:
                        new_id = upsert_incidente(inc_para_pa, DEFAULT_DB_PATH, prefixo_id=prefixo_id, forcar_estado=True)
                        st.session_state["last_saved_id"] = new_id
                        st.session_state["_sigeac_toast"] = f"Incidente salvo localmente com ID {new_id}!"
                        st.rerun()

        with st.expander("Ver JSON Power Automate (53 colunas)"):
            st.json(pa_payload)

# === TAB MEUS PROCESSOS (FILA INDIVIDUAL & ALERTAS SLA POR SERVIDOR) ===
with tab_meus:
    st.subheader("👤 Meus Processos Atribuídos & Alertas de SLA")
    if df_incidentes_vivo.empty:
        st.info("Base vazia. Nenhum processo carregado ainda.")
    else:
        df_mp_base = df_incidentes_vivo.copy()
        df_mp_base["dt_inc"] = pd.to_datetime(df_mp_base["data_incidente"], errors="coerce")
        df_mp_base["dt_dil"] = pd.to_datetime(df_mp_base["data_1a_diligencia"], errors="coerce")
        p_sla1_m = int(gov_cfg.get("prazo_1a_diligencia_dias", 30))
        p_sla2_m = int(gov_cfg.get("prazo_valvula_escape_dias", 45))

        srvs_disp = sorted([
            s for s in df_mp_base["servidor_responsavel"].fillna("").astype(str).str.strip().unique().tolist()
            if s and s.lower() not in {"nan", "none"}
        ])
        if eh_admin_real or perms["concluir_arquivar"]:
            opcs_srv = ["(Meu usuário: " + nome_usuario + ")"] + srvs_disp
            sel_srv = st.selectbox("Visualizar fila do servidor:", opcs_srv, key="mp_sel_srv")
            alvo_srv = nome_usuario if sel_srv.startswith("(Meu usuário:") else sel_srv
        else:
            alvo_srv = nome_usuario
            st.caption(f"Exibindo processos atribuídos a **{alvo_srv}**.")

        alvo_low = str(alvo_srv or "").strip().lower()
        primeiro_nome = alvo_low.split()[0] if alvo_low else ""
        srv_col = df_mp_base["servidor_responsavel"].fillna("").astype(str).str.lower()
        if alvo_low:
            df_mp = df_mp_base[srv_col.str.contains(alvo_low, regex=False) | (bool(primeiro_nome) & srv_col.str.contains(primeiro_nome, regex=False))].copy()
        else:
            df_mp = df_mp_base.iloc[0:0].copy()

        df_mp_abertos = df_mp[~df_mp["estado_investigacao"].isin(["5.Arquivado", "6.OEMA/Arquivamento Direto"])].copy()
        df_mp_est2 = df_mp[df_mp["estado_investigacao"] == "2.Investigação Iniciada"].copy()
        df_mp_est2["dias_sem_resposta"] = (pd.Timestamp.today() - df_mp_est2["dt_dil"]).dt.days
        mp_v30 = df_mp_est2[df_mp_est2["dias_sem_resposta"] > p_sla1_m]
        mp_v45 = df_mp_est2[df_mp_est2["dias_sem_resposta"] > p_sla2_m]
        mp_est3 = df_mp[df_mp["estado_investigacao"] == "3.Relatório Recebido"]

        mk1, mk2, mk3, mk4, mk5 = st.columns(5)
        mk1.metric("Total Atribuídos", len(df_mp))
        mk2.metric("Em Aberto", len(df_mp_abertos))
        mk3.metric(f"Reiteração (> {p_sla1_m}d)", len(mp_v30), delta_color="inverse")
        mk4.metric(f"Válvula Escape (> {p_sla2_m}d)", len(mp_v45), delta_color="inverse")
        mk5.metric("Aguardando Análise (Est. 3)", len(mp_est3))

        if len(mp_v45) > 0:
            st.error(f"🚨 **{len(mp_v45)} processo(s)** acima de **{p_sla2_m} dias** sem resposta (Válvula de Escape — avaliar encaminhamento à DILIC/Fiscalização).")
        elif len(mp_v30) > 0:
            st.warning(f"⚠️ **{len(mp_v30)} processo(s)** acima de **{p_sla1_m} dias** sem resposta (emitir Ofício de Reiteração M12).")
        if len(mp_est3) > 0:
            st.info(f"📥 **{len(mp_est3)} processo(s)** com relatório recebido aguardando sua análise conclusiva.")

        filtro_mp = st.radio("Mostrar:", ["Em Aberto", "Apenas Alertas (>30d / Est. 3)", "Todos os Atribuídos"], horizontal=True, key="mp_radio")
        if filtro_mp == "Em Aberto":
            df_mp_show = df_mp_abertos
        elif filtro_mp == "Apenas Alertas (>30d / Est. 3)":
            ids_alerta = set(mp_v30["id_incidente"].tolist()) | set(mp_est3["id_incidente"].tolist())
            df_mp_show = df_mp[df_mp["id_incidente"].isin(ids_alerta)]
        else:
            df_mp_show = df_mp

        if df_mp_show.empty:
            st.success("Nenhum processo pendente nesse filtro!")
        else:
            cols_mp = [c for c in ["id_incidente", "processo_tramitacao_sei", "nro_siema", "estado_investigacao", "prioridade", "origem", "empresa", "data_incidente", "data_1a_diligencia", "servidor_responsavel"] if c in df_mp_show.columns]
            st.caption("💡 Clique em uma linha para enviá-la automaticamente para edição na aba **2. Andamento & Edição**.")
            ev_mp = st.dataframe(
                df_mp_show[cols_mp].reset_index(drop=True),
                use_container_width=True,
                hide_index=True,
                height=340,
                on_select="rerun",
                selection_mode="single-row",
                key="tbl_meus_processos",
            )
            if ev_mp and getattr(ev_mp, "selection", None) and ev_mp.selection.rows:
                idx_mp = ev_mp.selection.rows[0]
                sel_mp_id = str(df_mp_show.iloc[idx_mp]["id_incidente"])
                st.session_state["selected_inc_id_edit"] = sel_mp_id
                st.success(f"Processo **`{sel_mp_id}`** selecionado! Abra a aba **2. Andamento & Edição** para editar diretamente.")


# === TAB 2: ANDAMENTO & EDIÇÃO (LIVE SHAREPOINT + PATCH DELTA + DATA RELATÓRIO + AUTO) ===
with tab2:
    st.subheader("Atualização de Andamento e Tramitação (1ª Diligência → Arquivamento)")
    if df_incidentes_vivo.empty:
        st.info("Nenhum incidente encontrado. Use a aba **1. Triagem** ou carregue a base demo na aba **6. Biblioteca & Catálogos**.")
    else:
        df_flt = df_incidentes_vivo.copy()
        filtro_txt = st.text_input("🔎 Busca rápida (ID, Processo SEI, SIEMA, Empresa, Município ou Produto):", placeholder="Ex.: SGC-SP-2026, 02001., Óleo Diesel, Petrobras...")

        with st.expander("🧰 Filtros Avançados (SIEMA, Processo SEI, Datas, Servidor, Empresa, Produto, Tipologia, Status)", expanded=False):
            fi1, fi2 = st.columns(2)
            f_siema = fi1.text_input("Nº SIEMA:", value="", placeholder="Ex.: 202541561209", key="flt_siema")
            f_proc_sei = fi2.text_input("Nº Processo SEI (Origem ou Tramitação):", value="", placeholder="Ex.: 02001.012568/2025-55 ou 012568", key="flt_proc_sei")
            fc1, fc2, fc3, fc4 = st.columns(4)
            with fc1:
                f_dt_ini = st.text_input("Data Incidente (De — AAAA-MM-DD):", value="", key="flt_dt_ini")
                f_dt_fim = st.text_input("Data Incidente (Até — AAAA-MM-DD):", value="", key="flt_dt_fim")
            with fc2:
                opts_srv_f = sorted([x for x in df_flt["servidor_responsavel"].fillna("").astype(str).str.strip().unique() if x])
                f_srv = st.multiselect("Servidor Responsável:", opts_srv_f, key="flt_srv")
                opts_est_f = sorted([x for x in df_flt["estado_investigacao"].fillna("").astype(str).str.strip().unique() if x])
                f_est = st.multiselect("Estado de Investigação:", opts_est_f, key="flt_est")
            with fc3:
                opts_ori_f = sorted([x for x in df_flt["origem"].fillna("").astype(str).str.strip().unique() if x])
                f_ori = st.multiselect("Tipologia / Origem:", opts_ori_f, key="flt_ori")
                opts_pri_f = sorted([x for x in df_flt["prioridade"].fillna("").astype(str).str.strip().unique() if x])
                f_pri = st.multiselect("Prioridade:", opts_pri_f, key="flt_pri")
            with fc4:
                opts_emp_f = sorted([x for x in df_flt["empresa"].fillna("").astype(str).str.strip().unique() if x])
                f_emp = st.multiselect("Empresa:", opts_emp_f, key="flt_emp")
                opts_prd_f = sorted([x for x in df_flt["produto_harmonizado"].fillna("").astype(str).str.strip().unique() if x])
                f_prd = st.multiselect("Produto:", opts_prd_f, key="flt_prd")

        if filtro_txt.strip():
            q = filtro_txt.strip().lower()
            cols_busca = [c for c in ["id_incidente", "processo_origem_sei", "processo_tramitacao_sei", "nro_siema", "empresa", "municipio", "produto_harmonizado", "servidor_responsavel"] if c in df_flt.columns]
            mask = df_flt[cols_busca].fillna("").astype(str).apply(lambda col: col.str.lower().str.contains(q, regex=False)).any(axis=1)
            df_flt = df_flt[mask]
        if f_siema.strip():
            qs = f_siema.strip().lower()
            df_flt = df_flt[df_flt["nro_siema"].fillna("").astype(str).str.lower().str.contains(qs, regex=False)]
        if f_proc_sei.strip():
            qp = f_proc_sei.strip().lower()
            m_po = df_flt["processo_origem_sei"].fillna("").astype(str).str.lower().str.contains(qp, regex=False) if "processo_origem_sei" in df_flt.columns else False
            m_pt = df_flt["processo_tramitacao_sei"].fillna("").astype(str).str.lower().str.contains(qp, regex=False) if "processo_tramitacao_sei" in df_flt.columns else False
            df_flt = df_flt[m_po | m_pt]
        if f_dt_ini.strip():
            df_flt = df_flt[pd.to_datetime(df_flt["data_incidente"], errors="coerce") >= pd.to_datetime(f_dt_ini.strip(), errors="coerce")]
        if f_dt_fim.strip():
            df_flt = df_flt[pd.to_datetime(df_flt["data_incidente"], errors="coerce") <= pd.to_datetime(f_dt_fim.strip(), errors="coerce")]
        if f_srv:
            df_flt = df_flt[df_flt["servidor_responsavel"].fillna("").astype(str).str.strip().isin(f_srv)]
        if f_est:
            df_flt = df_flt[df_flt["estado_investigacao"].fillna("").astype(str).str.strip().isin(f_est)]
        if f_ori:
            df_flt = df_flt[df_flt["origem"].fillna("").astype(str).str.strip().isin(f_ori)]
        if f_pri:
            df_flt = df_flt[df_flt["prioridade"].fillna("").astype(str).str.strip().isin(f_pri)]
        if f_emp:
            df_flt = df_flt[df_flt["empresa"].fillna("").astype(str).str.strip().isin(f_emp)]
        if f_prd:
            df_flt = df_flt[df_flt["produto_harmonizado"].fillna("").astype(str).str.strip().isin(f_prd)]

        st.caption(f"Mostrando **{len(df_flt)}** de **{len(df_incidentes_vivo)}** registros — selecione 1 linha para edição individual ou marque várias linhas para **Edição em Lote**.")
        if df_flt.empty:
            st.warning("Nenhum registro encontrado para os filtros selecionados.")
        else:
            df_t2_view = df_flt.head(500).reset_index(drop=True)
            cols_view_t2 = [c for c in ["id_incidente", "processo_tramitacao_sei", "nro_siema", "estado_investigacao", "prioridade", "origem", "empresa", "produto_harmonizado", "municipio", "data_incidente", "servidor_responsavel"] if c in df_t2_view.columns]
            ev_t2 = st.dataframe(
                df_t2_view[cols_view_t2],
                use_container_width=True,
                hide_index=True,
                height=260,
                on_select="rerun",
                selection_mode="multi-row",
                key="tbl_tab2_inc",
            )
            sel_rows_t2 = list(ev_t2.selection.rows) if (ev_t2 and getattr(ev_t2, "selection", None) and ev_t2.selection.rows) else []
            if len(sel_rows_t2) == 1:
                st.session_state["selected_inc_id_edit"] = str(df_t2_view.iloc[sel_rows_t2[0]]["id_incidente"])

            if perms["concluir_arquivar"]:
                n_marc = len(sel_rows_t2)
                lbl_lote = f"📦 Edição em Lote — Atribuição & Estado ({n_marc} selecionado(s) | {len(df_flt)} filtrado(s))"
                with st.expander(lbl_lote, expanded=(n_marc > 1)):
                    alvos_opcs = []
                    if n_marc > 0:
                        alvos_opcs.append(f"Somente os {n_marc} registro(s) marcado(s) na tabela")
                    alvos_opcs.append(f"Todos os {len(df_flt)} registro(s) filtrados acima")
                    escopo_lote = st.radio("Aplicar em:", alvos_opcs, horizontal=True, key="lote_escopo_t2")

                    srvs_lote = set(
                        s for s in df_incidentes_vivo["servidor_responsavel"].fillna("").astype(str).str.strip().tolist()
                        if s and s.lower() not in {"nan", "none"}
                    )
                    if not df_servidores.empty and "Servidor" in df_servidores.columns:
                        srvs_lote.update(
                            s for s in df_servidores["Servidor"].fillna("").astype(str).str.strip().tolist()
                            if s and s.lower() not in {"nan", "none"}
                        )
                    opcs_srv_lote = ["(Manter atual)"] + sorted(srvs_lote) + ["(Digitar outro nome...)"]
                    opcs_est_lote = ["(Manter atual)"] + list(ESTADOS_INVESTIGACAO)

                    bl1, bl2 = st.columns(2)
                    with bl1:
                        novo_srv_sel = st.selectbox("Nova Atribuição (Servidor Responsável):", opcs_srv_lote, key="lote_novo_srv")
                        novo_srv_txt = ""
                        if novo_srv_sel == "(Digitar outro nome...)":
                            novo_srv_txt = st.text_input("Nome do servidor:", value="", key="lote_novo_srv_txt").strip()
                    with bl2:
                        novo_est_sel = st.selectbox("Novo Estado da Tramitação:", opcs_est_lote, key="lote_novo_est")
                        preencher_dt_arq = st.checkbox(
                            "Se mudar para '5.Arquivado', preencher Data do Arquivamento com hoje (se vazia)",
                            value=True,
                            key="lote_dt_arq_hoje",
                        )

                    srv_final_lote = novo_srv_txt if novo_srv_sel == "(Digitar outro nome...)" else ("" if novo_srv_sel == "(Manter atual)" else novo_srv_sel)
                    est_final_lote = "" if novo_est_sel == "(Manter atual)" else novo_est_sel

                    df_alvos_lote = df_t2_view.iloc[sel_rows_t2].copy() if (n_marc > 0 and escopo_lote.startswith("Somente")) else df_flt.copy()
                    ids_lote = df_alvos_lote["id_incidente"].astype(str).tolist()

                    if st.button(
                        f"💾 Aplicar Alteração em Lote ({len(ids_lote)} registro(s))",
                        type="primary",
                        disabled=(not ids_lote or (not srv_final_lote and not est_final_lote)),
                        key="btn_apply_lote_t2",
                    ):
                        if not permitir_acao_sem_duplo_clique(st.session_state, "batch_edit_t2", 4.0):
                            st.warning("Aguarde alguns segundos antes de clicar novamente.")
                        else:
                            prog_l = st.progress(0.0, text="Aplicando alterações em lote...")
                            ok_l, errs_l = 0, []
                            df_work_l = df_incidentes_vivo.copy()
                            hoje_iso = date.today().isoformat()
                            for i_l, id_l in enumerate(ids_lote, start=1):
                                hit_l = df_work_l[df_work_l["id_incidente"].astype(str) == id_l]
                                if hit_l.empty:
                                    continue
                                rec_l = hit_l.iloc[0].to_dict()
                                campos_l = {}
                                if srv_final_lote:
                                    campos_l["servidor_responsavel"] = srv_final_lote
                                if est_final_lote:
                                    campos_l["estado_investigacao"] = est_final_lote
                                    if est_final_lote == "5.Arquivado" and preencher_dt_arq and not str(rec_l.get("data_arquivamento") or "").strip():
                                        campos_l["data_arquivamento"] = hoje_iso
                                rec_l.update(campos_l)
                                if usar_sp_inc:
                                    pay_l = build_power_automate_payload(
                                        rec_l,
                                        {"fluxo_id": rec_l.get("fluxo_id", ""), "prazo_dias": int(rec_l.get("prazo_relatorio_dias") or 30), "alertar_chefe": False},
                                        acao="Upsert",
                                        forcar_estado=bool(est_final_lote),
                                    )
                                    ok_r, msg_r = upsert_incidente_sp(creds["url_incidentes"], creds["webhook_key"], pay_l)
                                    if ok_r:
                                        df_work_l = aplicar_delta_local_df(df_work_l, id_l, rec_l)
                                        ok_l += 1
                                    else:
                                        errs_l.append(f"{id_l}: {msg_r}")
                                    time.sleep(0.15)
                                else:
                                    update_incidente_andamento(
                                        id_l, campos_l, DEFAULT_DB_PATH,
                                        permitir_encerramento=True,
                                        forcar_estado=bool(est_final_lote),
                                    )
                                    ok_l += 1
                                prog_l.progress(i_l / len(ids_lote), text=f"Atualizando {i_l}/{len(ids_lote)}: {id_l}")
                            if usar_sp_inc:
                                st.session_state["df_incidentes_sp"] = df_work_l
                            if errs_l:
                                st.warning(f"{ok_l} atualizado(s), {len(errs_l)} falha(s): " + "; ".join(errs_l[:5]))
                            else:
                                st.session_state["_sigeac_toast"] = f"{ok_l} incidente(s) atualizado(s) em lote!"
                                st.rerun()

            opcs = df_flt["id_incidente"].tolist()[:500]
            pre_id = st.session_state.get("selected_inc_id_edit", "")
            idx_sel_t2 = opcs.index(pre_id) if pre_id in opcs else 0
            id_sel = st.selectbox(
                "Incidente em edição:",
                opcs,
                index=idx_sel_t2,
                format_func=lambda i: f"{i} | {df_flt.loc[df_flt['id_incidente']==i, 'processo_tramitacao_sei'].values[0]} | {df_flt.loc[df_flt['id_incidente']==i, 'estado_investigacao'].values[0]}",
            )
            row = df_flt[df_flt["id_incidente"] == id_sel].iloc[0].to_dict()
            st.caption(f"**Empresa:** {row.get('empresa','-')} | **Origem:** {row.get('origem','-')} | **Prioridade:** {row.get('prioridade','-')} | **Status atual:** `{row.get('estado_investigacao','-')}`")
            if viaprev_cfg.get("app_url") and str(row.get("origem") or "") not in ORIGENS_MARINHAS:
                st.link_button("🚊 Planejar Vistoria no ViaPrev", viaprev_cfg["app_url"])

            if not perms["editar_andamento_inicial"]:
                st.info("👁️ Modo somente leitura (Perfil **Visualização**).")
            else:
                with st.expander("📂 Reanalisar ZIP Atualizado deste Processo (Detectar Mudanças & Próximos Passos)", expanded=False):
                    st.caption("Suba o ZIP mais recente deste processo SEI (ex.: após retorno de Unidade Técnica ou relatório da empresa) para comparar alterações nos dados iniciais e sugerir os próximos encaminhamentos.")
                    up_t2 = st.file_uploader("ZIP atualizado do SEI:", type=["zip", "pdf"], key=f"up_t2_re_{id_sel}")
                    if up_t2 is not None:
                        meta_t2 = parse_sei_bundle(up_t2.read(), up_t2.name, jurisdicoes_uf=jurs_json, uf_acidente=uf_ativa)
                        ev_t2 = meta_t2.get("evolucao") or {}
                        rem_2 = f"SEI `{ev_t2['sei_1a_remessa']}` ({ev_t2.get('data_1a_remessa') or '-'})" if ev_t2.get("sei_1a_remessa") else "—"
                        dil_2 = f"**{ev_t2.get('tipo_1a_diligencia') or 'Ato'}** SEI `{ev_t2['sei_1a_diligencia']}` ({ev_t2.get('data_1a_diligencia') or '-'})" if ev_t2.get("sei_1a_diligencia") else "*Pendente (sem ato do Nupaem/UT)*"
                        st.caption(f"📨 **1ª Remessa (Ceneac → UF):** {rem_2}  |  📌 **1ª Diligência:** {dil_2}")
                        ult_t2 = ev_t2.get("ultimo_tramite") or {}
                        if ult_t2.get("sei"):
                            st.caption(f"Último despacho detectado: **SEI {ult_t2['sei']}** ({ult_t2.get('data') or '-'}) · De: **{ult_t2.get('de') or '-'}** → Para: **{ult_t2.get('para') or '-'}**")
                        for rt_2 in ev_t2.get("retificacoes", []):
                            st.warning(f"📌 {rt_2}")
                        for px_2 in ev_t2.get("proximos_encaminhamentos", []):
                            st.info(px_2)

                        diffs_t2 = comparar_com_registro_existente(meta_t2, row)
                        if not diffs_t2:
                            st.success("Os dados salvos na base já estão alinhados com os documentos deste ZIP.")
                        else:
                            st.markdown("**Diferenças / Novos documentos detectados (Base Atual × Autos Atualizados):**")
                            df_diff_t2 = pd.DataFrame(diffs_t2)
                            st.dataframe(
                                df_diff_t2[["rotulo", "valor_base", "valor_autos", "tipo"]].rename(
                                    columns={"rotulo": "Campo", "valor_base": "Na Base Atual", "valor_autos": "Nos Autos (ZIP)", "tipo": "Tipo"}
                                ),
                                use_container_width=True,
                                hide_index=True,
                            )
                            campos_escolhidos = st.multiselect(
                                "Selecione quais atualizações aplicar neste registro:",
                                options=[d["campo"] for d in diffs_t2],
                                default=[d["campo"] for d in diffs_t2 if d["tipo"] == "Novo dado" or d["campo"] in {"municipio", "localidade"}],
                                format_func=lambda c: next((f"{d['rotulo']}: {d['valor_base']} → {d['valor_autos']}" for d in diffs_t2 if d["campo"] == c), c),
                                key=f"ms_diff_{id_sel}",
                            )
                            if st.button("✨ Aplicar Alterações Selecionadas na Base", type="primary", disabled=not campos_escolhidos, key=f"btn_apply_diff_{id_sel}"):
                                updates_diff = {}
                                for d in diffs_t2:
                                    if d["campo"] in campos_escolhidos:
                                        if d["campo"] in {"sei_doc_final", "data_doc_final", "tipo_doc_final", "autor_doc_final", "unidade_doc_final", "data_arquivamento"} and not perms["concluir_arquivar"]:
                                            continue
                                        if d["campo"] == "estado_investigacao" and not perms["concluir_arquivar"]:
                                            continue
                                        updates_diff[d["campo"]] = float(d["valor_autos"]) if d["campo"] == "quantidade" else d["valor_autos"]
                                        if d["campo"] == "municipio":
                                            j_new = _lookup_jurisdicao_unificado(d["valor_autos"], jurs_json)
                                            if j_new:
                                                updates_diff["jurisdicao"] = j_new
                                if updates_diff:
                                    if usar_sp_inc:
                                        rec_m2 = {**row, **updates_diff}
                                        forcar_re = "estado_investigacao" in updates_diff
                                        if not forcar_re:
                                            rec_m2["estado_investigacao"] = calcular_estado_investigacao(rec_m2)
                                        pay_m2 = build_power_automate_payload(
                                            rec_m2, {"fluxo_id": rec_m2.get("fluxo_id", ""), "prazo_dias": int(rec_m2.get("prazo_relatorio_dias") or 30), "alertar_chefe": False},
                                            acao="Upsert",
                                            forcar_estado=forcar_re,
                                        )
                                        ok_m2, msg_m2 = upsert_incidente_sp(creds["url_incidentes"], creds["webhook_key"], pay_m2)
                                        if ok_m2:
                                            st.session_state["df_incidentes_sp"] = aplicar_delta_local_df(df_incidentes_vivo, id_sel, rec_m2)
                                            st.session_state["_sigeac_toast"] = f"{id_sel} atualizado ({len(updates_diff)} campo(s)) → {rec_m2['estado_investigacao']}"
                                            st.rerun()
                                        else:
                                            st.error(f"Falha ao atualizar no SharePoint: {msg_m2}")
                                    else:
                                        upd_r2 = update_incidente_andamento(id_sel, updates_diff, DEFAULT_DB_PATH, permitir_encerramento=perms["concluir_arquivar"])
                                        st.session_state["_sigeac_toast"] = f"{id_sel} atualizado → {upd_r2['estado_investigacao']}"
                                        st.rerun()

                # Edição Completa do Comunicado (v1.14 — todos os campos abertos + Empresa <-> CNPJ bidirecional)
                pfx_e = f"t2_{id_sel}"
                seed_e_key = f"_t2_ed_seed_{id_sel}"
                row_sig = f"{row.get('empresa','')}|{row.get('cnpj','')}|{row.get('licenciamento','')}"
                if st.session_state.get(seed_e_key) != row_sig:
                    c_r = str(row.get("cnpj") or "").strip()
                    e_r = str(row.get("empresa") or "").strip()
                    hit_r = _lookup_empresa_unificado(c_r, e_r, emps_cat_json, lics_nac)
                    if e_r in emp_by_name_unif:
                        st.session_state[f"{pfx_e}_emp_sel"] = e_r
                        st.session_state[f"{pfx_e}_emp_txt"] = ""
                    elif hit_r and str(hit_r.get("empresa") or "").strip() in emp_by_name_unif:
                        st.session_state[f"{pfx_e}_emp_sel"] = str(hit_r["empresa"]).strip()
                        st.session_state[f"{pfx_e}_emp_txt"] = ""
                    elif e_r:
                        st.session_state[f"{pfx_e}_emp_sel"] = _EMP_OUTRA_OPC
                        st.session_state[f"{pfx_e}_emp_txt"] = e_r
                    else:
                        st.session_state[f"{pfx_e}_emp_sel"] = ""
                        st.session_state[f"{pfx_e}_emp_txt"] = ""
                    st.session_state[f"{pfx_e}_cnpj"] = c_r or (str(hit_r.get("cnpj") or "").strip() if hit_r else "")
                    lic_r = str(row.get("licenciamento") or "").strip()
                    st.session_state[f"{pfx_e}_lic"] = lic_r if lic_r in {"Federal", "Estadual", "Municipal"} else "Federal"
                    st.session_state[seed_e_key] = row_sig

                if st.session_state.get(f"{pfx_e}_emp_sel") not in opcs_empresas_unif:
                    st.session_state[f"{pfx_e}_emp_sel"] = ""

                with st.container(border=True):
                    st.markdown(f"#### ✏️ Edição Completa do Comunicado `{id_sel}`")
                    et_id, et_emp, et_geo, et_tram = st.tabs([
                        "📋 1. Identificação & Risco",
                        "🏢 2. Empresa, Origem & Produto",
                        "📍 3. Localização & Geografia",
                        "📌 4. Diligências, Conclusão & Autuação",
                    ])

                    dis_conc = not perms["concluir_arquivar"]

                    with et_id:
                        i1, i2, i3 = st.columns(3)
                        with i1:
                            ed_proc_orig = st.text_input("Processo SEI (Origem):", value=str(row.get("processo_origem_sei") or ""), key=f"{pfx_e}_po")
                            ed_proc_tram = st.text_input("Processo SEI (Tramitação):", value=str(row.get("processo_tramitacao_sei") or ""), key=f"{pfx_e}_pt")
                            ed_siema = st.text_input("Nº SIEMA:", value=str(row.get("nro_siema") or ""), key=f"{pfx_e}_siema")
                            val_opcs = ["", "Validado", "Não Validado"]
                            val_cur = str(row.get("validacao") or "").strip()
                            if val_cur and val_cur not in val_opcs:
                                val_opcs.append(val_cur)
                            ed_valid = st.selectbox("Validação SIEMA:", val_opcs, index=val_opcs.index(val_cur) if val_cur in val_opcs else 0, key=f"{pfx_e}_val")
                        with i2:
                            ed_cadinc = st.text_input("CADINC (Petrobras):", value=str(row.get("cadinc") or ""), key=f"{pfx_e}_cad")
                            ed_dt_inc = st.text_input("Data do Incidente (AAAA-MM-DD):", value=str(row.get("data_incidente") or ""), key=f"{pfx_e}_dtinc")
                            ed_dt_rem = st.text_input("Data 1ª Remessa (AAAA-MM-DD):", value=str(row.get("data_1a_remessa") or ""), key=f"{pfx_e}_dtrem")
                            ed_prazo = st.number_input("Prazo Relatório (dias):", value=int(pd.to_numeric(row.get("prazo_relatorio_dias"), errors="coerce") or 30), min_value=1, max_value=365, key=f"{pfx_e}_prz")
                        with i3:
                            ed_srv_resp = st.text_input("Servidor Responsável (Atribuição):", value=str(row.get("servidor_responsavel") or ""), key=f"{pfx_e}_srv")
                            ed_fluxo = st.text_input("Fluxo ID:", value=str(row.get("fluxo_id") or ""), key=f"{pfx_e}_flx")
                            prio_opcs = ["", "Prioritário", "Não Prioritário"]
                            prio_cur = str(row.get("prioridade") or "").strip()
                            if prio_cur and prio_cur not in prio_opcs:
                                prio_opcs.append(prio_cur)
                            ed_prio = st.selectbox("Prioridade:", prio_opcs, index=prio_opcs.index(prio_cur) if prio_cur in prio_opcs else 0, key=f"{pfx_e}_prio")
                            ed_nivel = st.text_input("Nível de Risco:", value=str(row.get("nivel_risco") or ""), key=f"{pfx_e}_nvl")
                            sc_cur = pd.to_numeric(row.get("score_risco"), errors="coerce")
                            ed_score = st.number_input("Score de Risco:", value=float(sc_cur) if pd.notna(sc_cur) else 0.0, step=0.5, format="%.2f", key=f"{pfx_e}_scr")

                    with et_emp:
                        m1, m2 = st.columns(2)
                        with m1:
                            st.markdown("**Empresa & Licenciamento**")
                            emp_sel_t2 = st.selectbox(
                                "Empresa (lista pesquisável — preenche CNPJ):",
                                opcs_empresas_unif,
                                key=f"{pfx_e}_emp_sel",
                                on_change=_sync_empresa_para_cnpj,
                                args=(pfx_e, emp_by_name_unif),
                            )
                            if emp_sel_t2 == _EMP_OUTRA_OPC:
                                ed_empresa = st.text_input("Nome da Empresa (digitar):", key=f"{pfx_e}_emp_txt")
                            else:
                                ed_empresa = emp_sel_t2

                            ed_cnpj = st.text_input(
                                "CNPJ (digite para preencher Empresa):",
                                key=f"{pfx_e}_cnpj",
                                on_change=_sync_cnpj_para_empresa,
                                args=(pfx_e, emps_cat_json, lics_nac, emp_by_name_unif),
                            )
                            emp_hit_t2 = _lookup_empresa_unificado(ed_cnpj, ed_empresa, emps_cat_json, lics_nac)
                            if (ed_cnpj.strip() or ed_empresa.strip()) and not emp_hit_t2:
                                if st.button("🏢 Cadastrar esta Empresa no Catálogo", key=f"{pfx_e}_btn_cad_emp"):
                                    _modal_cadastrar_empresa(
                                        cnpj_init=ed_cnpj.strip(),
                                        empresa_init=ed_empresa.strip(),
                                        lic_init=str(st.session_state.get(f"{pfx_e}_lic") or "Federal"),
                                        tipologia_init=str(row.get("origem") or ""),
                                    )
                            lic_opcs_e = ["Federal", "Estadual", "Municipal"]
                            if st.session_state.get(f"{pfx_e}_lic") not in lic_opcs_e:
                                st.session_state[f"{pfx_e}_lic"] = "Federal"
                            ed_lic = st.selectbox("Competência Licenciamento:", lic_opcs_e, key=f"{pfx_e}_lic")

                            orig_opcs_e = [""] + sorted(set(list(ORIGENS_MARINHAS | ORIGENS_TERRESTRES) + (vocab_json.get("origens") or [])))
                            orig_cur_e = str(row.get("origem") or "").strip()
                            if orig_cur_e and orig_cur_e not in orig_opcs_e:
                                orig_opcs_e.append(orig_cur_e)
                            ed_origem = st.selectbox("Origem do Acidente:", orig_opcs_e, index=orig_opcs_e.index(orig_cur_e) if orig_cur_e in orig_opcs_e else 0, key=f"{pfx_e}_ori")

                        with m2:
                            st.markdown("**Produto, Volume & Ambiente**")
                            prods_cat_map_e = {
                                str(p.get("nome_comercial") or "").strip().lower(): p
                                for p in (prods_cat_json or [])
                                if str(p.get("nome_comercial") or "").strip()
                            }
                            nomes_prods_e = sorted([str(p.get("nome_comercial") or "").strip() for p in (prods_cat_json or []) if str(p.get("nome_comercial") or "").strip()])
                            prod_cur_e = str(row.get("produto_harmonizado") or row.get("residuo_potencial") or "").strip()
                            opcs_prd_e = ["", "➕ Outro (digitar manualmente)"] + nomes_prods_e
                            if prod_cur_e and prod_cur_e in nomes_prods_e:
                                idx_pe = opcs_prd_e.index(prod_cur_e)
                                prd_txt_def = ""
                            elif prod_cur_e:
                                idx_pe = 1
                                prd_txt_def = prod_cur_e
                            else:
                                idx_pe = 0
                                prd_txt_def = ""
                            prd_sel_e = st.selectbox("Produto (catálogo pesquisável):", opcs_prd_e, index=idx_pe, key=f"{pfx_e}_prd_sel")
                            if prd_sel_e == "➕ Outro (digitar manualmente)":
                                ed_produto = st.text_input("Nome do Produto (digitar):", value=prd_txt_def, key=f"{pfx_e}_prd_txt")
                            else:
                                ed_produto = prd_sel_e

                            # Se trocou para produto do catálogo, sugere ONU e Classe 9.966 se estiverem vazios
                            p_cat_hit_e = prods_cat_map_e.get(ed_produto.strip().lower(), {}) if ed_produto else {}
                            onu_cur_e = str(row.get("nro_onu") or "").strip() or str(p_cat_hit_e.get("nro_onu") or "")
                            cls9_cur_e = str(row.get("classe_perigo_9966") or "").strip()
                            if (not cls9_cur_e or cls9_cur_e == "Sem Informação") and p_cat_hit_e:
                                cls9_cur_e = str(p_cat_hit_e.get("classe_9966") or p_cat_hit_e.get("nocividade_pura") or cls9_cur_e)

                            p_c1, p_c2 = st.columns(2)
                            ed_onu = p_c1.text_input("Nº ONU:", value=onu_cur_e, key=f"{pfx_e}_onu")
                            opcs_c9_e = [""] + _OPCS_CLASSE_9966_T1
                            if cls9_cur_e and cls9_cur_e not in opcs_c9_e:
                                opcs_c9_e.append(cls9_cur_e)
                            ed_cls9966 = p_c2.selectbox("Classe 9.966 / Nocividade:", opcs_c9_e, index=opcs_c9_e.index(cls9_cur_e) if cls9_cur_e in opcs_c9_e else 0, key=f"{pfx_e}_c9")

                            q_c1, q_c2 = st.columns(2)
                            q_cur_e = pd.to_numeric(row.get("quantidade"), errors="coerce")
                            ed_qtd = q_c1.number_input("Quantidade:", value=float(q_cur_e) if pd.notna(q_cur_e) else 0.0, min_value=0.0, format="%.4f", key=f"{pfx_e}_qtd")
                            unid_opcs_e = ["", "m3", "t", "unidade"]
                            u_cur_e = str(row.get("unidade") or "m3").strip()
                            if u_cur_e and u_cur_e not in unid_opcs_e:
                                unid_opcs_e.append(u_cur_e)
                            ed_unid = q_c2.selectbox("Unidade:", unid_opcs_e, index=unid_opcs_e.index(u_cur_e) if u_cur_e in unid_opcs_e else 1, key=f"{pfx_e}_unid")

                            amb_opcs_e = [""] + (vocab_json.get("ambientes") or ["Solo", "Rio/córrego", "Mar", "Nenhum", "Atmosfera", "Lago", "Praia", "Fauna", "Flora", "Unidade de Conservação Federal", "Unidade de Conservação Estadual/Municipal", "Outro(s)"])
                            amb_cur_e = str(row.get("ambiente_sensivel") or "").strip()
                            if amb_cur_e and amb_cur_e not in amb_opcs_e:
                                amb_opcs_e.append(amb_cur_e)
                            ed_amb = st.selectbox("Ambiente Sensível Afetado:", amb_opcs_e, index=amb_opcs_e.index(amb_cur_e) if amb_cur_e in amb_opcs_e else 0, key=f"{pfx_e}_amb")
                            cet_ed = st.checkbox(f"{unit_cfg.get('oema_sigla', 'OEMA')} atuou no local", value=str(row.get("cetesb_atuou", "0")).lower() in {"1", "true", "sim"}, key=f"{pfx_e}_cet")

                    with et_geo:
                        g1, g2 = st.columns(2)
                        with g1:
                            ed_mun = st.text_input("Município:", value=str(row.get("municipio") or ""), key=f"{pfx_e}_mun")
                            jur_cur_e = str(row.get("jurisdicao") or "").strip()
                            if not jur_cur_e and ed_mun.strip():
                                jur_cur_e = _lookup_jurisdicao_unificado(ed_mun.strip(), jurs_json)
                            ed_jur = st.text_input("Jurisdição (UT / Supes):", value=jur_cur_e, key=f"{pfx_e}_jur")
                            ed_loc = st.text_input("Localidade (Km / Trecho / Porto):", value=str(row.get("localidade") or ""), key=f"{pfx_e}_loc")
                            bac_opcs_e = [""] + (vocab_json.get("bacias") or ["Bacia de Santos", "Bacia de Campos", "Outras Bacias"])
                            bac_cur_e = str(row.get("bacia") or "").strip()
                            if bac_cur_e and bac_cur_e not in bac_opcs_e:
                                bac_opcs_e.append(bac_cur_e)
                            ed_bacia = st.selectbox("Bacia Sedimentar:", bac_opcs_e, index=bac_opcs_e.index(bac_cur_e) if bac_cur_e in bac_opcs_e else 0, key=f"{pfx_e}_bac")
                        with g2:
                            lat_cur_e = pd.to_numeric(row.get("lat_dec"), errors="coerce")
                            lon_cur_e = pd.to_numeric(row.get("lon_dec"), errors="coerce")
                            dist_cur_e = pd.to_numeric(row.get("dist_costa_km"), errors="coerce")
                            ed_lat = st.number_input("Latitude (SIRGAS2000):", value=float(lat_cur_e) if pd.notna(lat_cur_e) else 0.0, format="%.6f", key=f"{pfx_e}_lat")
                            ed_lon = st.number_input("Longitude (SIRGAS2000):", value=float(lon_cur_e) if pd.notna(lon_cur_e) else 0.0, format="%.6f", key=f"{pfx_e}_lon")
                            ed_dist = st.number_input("Distância da Costa (km):", value=float(dist_cur_e) if pd.notna(dist_cur_e) else 0.0, min_value=0.0, format="%.2f", key=f"{pfx_e}_dist")
                            prof_opcs_e = [""] + (vocab_json.get("faixas_profundidade") or ["0-500", "501 - 1000", "1001 - 1500", "1501 - 2000", "2001 - 2500", "Sem Informação"])
                            prof_cur_e = str(row.get("profundidade") or "").strip()
                            if prof_cur_e and prof_cur_e not in prof_opcs_e:
                                prof_opcs_e.append(prof_cur_e)
                            ed_prof = st.selectbox("Profundidade (m):", prof_opcs_e, index=prof_opcs_e.index(prof_cur_e) if prof_cur_e in prof_opcs_e else 0, key=f"{pfx_e}_prof")

                    with et_tram:
                        e1, e2 = st.columns(2)
                        with e1:
                            st.markdown("**Etapa de Apoio / Diligência**")
                            dt_dil = st.text_input("Data 1ª Diligência (AAAA-MM-DD):", value=str(row.get("data_1a_diligencia") or ""), key=f"{pfx_e}_dtdil")
                            sei_dil = st.text_input("Doc. SEI 1ª Diligência:", value=str(row.get("sei_1a_diligencia") or ""), key=f"{pfx_e}_seidil")
                            aut_dil = st.text_input("Autor 1ª Diligência:", value=str(row.get("autor_1a_diligencia") or nome_usuario), key=f"{pfx_e}_autdil")
                            dt_rel_rec = st.text_input("Data Relatório Recebido (AAAA-MM-DD):", value=str(row.get("data_relatorio_recebido") or ""), key=f"{pfx_e}_dtrel")
                            sei_rel = st.text_input("Relatório da Empresa (nº SEI):", value=str(row.get("sei_relatorio_empresa") or ""), key=f"{pfx_e}_seirel")
                            sei_vis = st.text_input("Relatório de Vistoria (nº SEI):", value=str(row.get("sei_vistoria") or ""), key=f"{pfx_e}_seivis")
                            obs_ed = st.text_area("Observações:", value=str(row.get("observacoes") or ""), height=85, key=f"{pfx_e}_obs")
                        with e2:
                            st.markdown("**Etapa Conclusiva & Autuação (Editor Regional+)**")
                            est_atual_row = str(row.get("estado_investigacao") or "1.Investigação Não Iniciada").strip()
                            opcs_est_ed = list(ESTADOS_INVESTIGACAO)
                            if est_atual_row and est_atual_row not in opcs_est_ed:
                                opcs_est_ed = [est_atual_row] + opcs_est_ed
                            est_ed = st.selectbox(
                                "Estado da Tramitação:",
                                opcs_est_ed,
                                index=opcs_est_ed.index(est_atual_row) if est_atual_row in opcs_est_ed else 0,
                                disabled=dis_conc,
                                key=f"{pfx_e}_est",
                            )
                            sei_fin = st.text_input("Doc. Análise Final (nº SEI):", value=str(row.get("sei_doc_final") or ""), disabled=dis_conc, key=f"{pfx_e}_seifin")
                            dt_fin = st.text_input("Data Doc. Final (AAAA-MM-DD):", value=str(row.get("data_doc_final") or ""), disabled=dis_conc, key=f"{pfx_e}_dtfin")
                            tipos_fin = ["", "Informação Técnica", "Laudo Técnico", "Laudo de Constatação", "Parecer", "Relatório de Vistoria", "Despacho", "Outros"]
                            tf_cur = str(row.get("tipo_doc_final") or "").strip()
                            if tf_cur and tf_cur not in tipos_fin:
                                tipos_fin.append(tf_cur)
                            tp_fin = st.selectbox("Tipo Doc. Final:", tipos_fin, index=tipos_fin.index(tf_cur) if tf_cur in tipos_fin else 0, disabled=dis_conc, key=f"{pfx_e}_tpfin")
                            aut_fin = st.text_input("Autor Doc. Final:", value=str(row.get("autor_doc_final") or ""), disabled=dis_conc, key=f"{pfx_e}_autfin")
                            unid_fin = st.text_input("Unidade Doc. Final:", value=str(row.get("unidade_doc_final") or ""), disabled=dis_conc, key=f"{pfx_e}_unidfin")
                            dt_arq = st.text_input("Data do Arquivamento (AAAA-MM-DD):", value=str(row.get("data_arquivamento") or ""), disabled=dis_conc, key=f"{pfx_e}_dtarq")
                            with st.expander("Auto de Infração (Opcional)", expanded=bool(row.get("nro_auto"))):
                                nro_ai = st.text_input("Nº Auto de Infração:", value=str(row.get("nro_auto") or ""), disabled=dis_conc, key=f"{pfx_e}_ai")
                                fiscal_ai = st.text_input("Fiscal / Agente:", value=str(row.get("fiscal") or ""), disabled=dis_conc, key=f"{pfx_e}_fisc")
                                dt_multa_ai = st.text_input("Data da Multa (AAAA-MM-DD):", value=str(row.get("data_multa") or ""), disabled=dis_conc, key=f"{pfx_e}_dtmul")
                                val_multa_ai = st.number_input("Valor da Multa (R$):", value=float(pd.to_numeric(row.get("valor_multa"), errors="coerce") or 0.0), min_value=0.0, step=1000.0, disabled=dis_conc, key=f"{pfx_e}_vmul")
                                proc_ai = st.text_input("Nº Processo Auto de Infração:", value=str(row.get("processo_ai") or ""), disabled=dis_conc, key=f"{pfx_e}_pai")

                    if st.button("💾 Salvar Todas as Alterações do Comunicado", type="primary", use_container_width=True, key=f"{pfx_e}_btn_save_all"):
                        if not permitir_acao_sem_duplo_clique(st.session_state, f"upd_{id_sel}", 3.0):
                            st.warning("Aguarde alguns segundos antes de clicar novamente.")
                        else:
                            campos_upd = {
                                "processo_origem_sei": ed_proc_orig.strip(),
                                "processo_tramitacao_sei": ed_proc_tram.strip(),
                                "nro_siema": ed_siema.strip(),
                                "validacao": ed_valid,
                                "cadinc": ed_cadinc.strip(),
                                "data_incidente": ed_dt_inc.strip(),
                                "data_1a_remessa": ed_dt_rem.strip(),
                                "prazo_relatorio_dias": int(ed_prazo),
                                "servidor_responsavel": ed_srv_resp.strip(),
                                "fluxo_id": ed_fluxo.strip(),
                                "prioridade": ed_prio,
                                "nivel_risco": ed_nivel.strip(),
                                "score_risco": (float(ed_score) if ed_score > 0 else row.get("score_risco")),
                                "empresa": ed_empresa.strip(),
                                "cnpj": ed_cnpj.strip(),
                                "licenciamento": ed_lic,
                                "origem": ed_origem,
                                "produto_harmonizado": ed_produto.strip(),
                                "residuo_potencial": ed_produto.strip(),
                                "nro_onu": ed_onu.strip(),
                                "classe_perigo_9966": ed_cls9966,
                                "quantidade": float(ed_qtd),
                                "unidade": ed_unid,
                                "ambiente_sensivel": ed_amb,
                                "cetesb_atuou": int(cet_ed),
                                "municipio": ed_mun.strip(),
                                "jurisdicao": ed_jur.strip() or (_lookup_jurisdicao_unificado(ed_mun.strip(), jurs_json) if ed_mun.strip() else ""),
                                "localidade": ed_loc.strip(),
                                "bacia": ed_bacia,
                                "lat_dec": (float(ed_lat) if ed_lat != 0.0 else None),
                                "lon_dec": (float(ed_lon) if ed_lon != 0.0 else None),
                                "dist_costa_km": (float(ed_dist) if ed_dist > 0.0 else None),
                                "profundidade": ed_prof,
                                "data_1a_diligencia": dt_dil.strip(),
                                "sei_1a_diligencia": sei_dil.strip(),
                                "autor_1a_diligencia": aut_dil.strip(),
                                "data_relatorio_recebido": dt_rel_rec.strip(),
                                "sei_relatorio_empresa": sei_rel.strip(),
                                "sei_vistoria": sei_vis.strip(),
                                "observacoes": obs_ed.strip(),
                            }
                            if perms["concluir_arquivar"]:
                                campos_upd.update({
                                    "sei_doc_final": sei_fin.strip(),
                                    "data_doc_final": dt_fin.strip(),
                                    "tipo_doc_final": tp_fin,
                                    "autor_doc_final": aut_fin.strip(),
                                    "unidade_doc_final": unid_fin.strip() or (sigla_unid if sei_fin.strip() else ""),
                                    "data_arquivamento": dt_arq.strip(),
                                    "nro_auto": nro_ai.strip(),
                                    "fiscal": fiscal_ai.strip(),
                                    "data_multa": dt_multa_ai.strip(),
                                    "valor_multa": (val_multa_ai if val_multa_ai > 0 else None),
                                    "processo_ai": proc_ai.strip(),
                                })
                            est_alterado_manual = perms["concluir_arquivar"] and (est_ed != est_atual_row)
                            if est_alterado_manual:
                                campos_upd["estado_investigacao"] = est_ed
                            elif perms["concluir_arquivar"] and row.get("estado_investigacao") == "0.Aguardando Revisão":
                                campos_upd["estado_investigacao"] = ""

                            if usar_sp_inc:
                                rec_merged = {**row, **campos_upd}
                                if not est_alterado_manual:
                                    rec_merged["estado_investigacao"] = calcular_estado_investigacao(rec_merged)
                                pay_upd = build_power_automate_payload(
                                    rec_merged,
                                    {"fluxo_id": rec_merged.get("fluxo_id", ""), "prazo_dias": int(rec_merged.get("prazo_relatorio_dias") or 30), "alertar_chefe": False},
                                    acao="Upsert",
                                    forcar_estado=est_alterado_manual,
                                )
                                ok_u, msg_u = upsert_incidente_sp(creds["url_incidentes"], creds["webhook_key"], pay_upd)
                                if ok_u:
                                    st.session_state["df_incidentes_sp"] = aplicar_delta_local_df(df_incidentes_vivo, id_sel, rec_merged)
                                    st.session_state[seed_e_key] = f"{rec_merged.get('empresa','')}|{rec_merged.get('cnpj','')}|{rec_merged.get('licenciamento','')}"
                                    st.session_state["_sigeac_toast"] = f"{id_sel} atualizado no SharePoint → {rec_merged['estado_investigacao']}"
                                    st.rerun()
                                else:
                                    st.error(f"Falha ao atualizar no SharePoint: {msg_u}")
                            else:
                                upd_rec = update_incidente_andamento(
                                    id_sel, campos_upd, DEFAULT_DB_PATH,
                                    permitir_encerramento=perms["concluir_arquivar"],
                                    forcar_estado=est_alterado_manual,
                                )
                                st.session_state["_sigeac_toast"] = f"{id_sel} atualizado → {upd_rec['estado_investigacao']}"
                                st.rerun()

                if perms["excluir_registro"]:
                    with st.expander("🗑️ Zona de Exclusão (Administrador)", expanded=False):
                        conf_del = st.checkbox(f"Confirmo a exclusão definitiva de `{id_sel}`", key=f"chk_del_{id_sel}")
                        if st.button("Excluir Registro", disabled=not conf_del, key=f"btn_del_{id_sel}"):
                            if usar_sp_inc:
                                ok_d, msg_d = excluir_incidente_sp(creds["url_incidentes"], creds["webhook_key"], id_sel)
                                if ok_d:
                                    st.session_state["df_incidentes_sp"] = aplicar_delta_local_df(df_incidentes_vivo, id_sel, excluir=True)
                                    st.session_state["_sigeac_toast"] = f"Registro {id_sel} excluído do SharePoint."
                                    st.rerun()
                                else:
                                    st.error(f"Falha ao excluir no SharePoint: {msg_d}")
                            elif delete_incidente(id_sel, DEFAULT_DB_PATH):
                                st.session_state["_sigeac_toast"] = f"Registro {id_sel} excluído."
                                st.rerun()

# === TAB 3: MINUTAS SEI (3 CAMADAS) ===
with tab3:
    st.subheader("Gerador de Minutas SEI (Local da Unidade + Biblioteca Nacional Opt-In)")
    inc = st.session_state.get("current_inc", {})
    risk = st.session_state.get("current_risk", {})
    fluxo = st.session_state.get("current_fluxo", {})
    parsed = st.session_state.get("parsed_sei", {})
    emp_db = st.session_state.get("current_emp", {})
    cont_ext = unit_cfg.get("contatos_externos") or {}

    base_ctx = {
        **inc,
        "uf_unidade": unit_cfg["uf"],
        "sigla_unidade": sigla_unid,
        "oema_sigla": unit_cfg.get("oema_sigla", "OEMA/CETESB"),
        "divisao_superior": unit_cfg["divisao_superior"],
        "superintendencia": unit_cfg["superintendencia"],
        "endereco_unidade": unit_cfg["endereco_unidade"],
        "email_unidade": unit_cfg["email_unidade"],
        "email_sede": unit_cfg["email_sede"],
        "capitania": cont_ext.get("marinha_capitania", "Capitania dos Portos"),
        "email_marinha": cont_ext.get("marinha_email", ""),
        "processo_sei": inc.get("processo_tramitacao_sei") or inc.get("processo_origem_sei") or "[Nº Processo SEI]",
        "processo_consolidado": fluxo.get("processo_consolidado", "[Processo Consolidado]"),
        "prazo_dias": int(gov_cfg.get("prazo_1a_diligencia_dias", 30)),
        "produto": inc.get("produto_harmonizado") or "[Produto]",
        "lat": inc.get("lat_dec", ""),
        "lon": inc.get("lon_dec", ""),
        "remetente_nome": operador_nome,
        "remetente_cargo": operador_cargo,
        "assinante_nome": assinante_nome,
        "assinante_cargo": assinante_cargo,
        "exigir_fispq": True,
        "exigir_residuos": True,
        "eh_rodovia": inc.get("origem") == "Rodovia",
        "por_ordem": True,
        "destinatario_unidade": f"CENEAC / UT-{inc.get('jurisdicao') or 'Circunscrição'}",
        "historico": parsed.get("historico", []),
        "alertas_auditoria": parsed.get("alertas_auditoria", []),
    }

    emails_disp = lib_store.list_templates_merged(uf_ativa, unit_cfg, tipo="email")
    docs_disp = lib_store.list_templates_merged(uf_ativa, unit_cfg, tipo="sei")

    if not emails_disp and not docs_disp:
        st.warning("Nenhum template encontrado. Conecte `URL_FLOW_ARQUIVOS` ou aponte `SIGEAC_DATA_DIR` para a pasta `SIGEAC`.")
    else:
        col_e, col_d = st.columns(2)
        with col_e:
            st.markdown("### ✉️ E-mail SEI (Texto Padrão)")
            if emails_disp:
                def_ek = fluxo.get("email_modelo")
                idx_e = next((i for i, x in enumerate(emails_disp) if x.get("chave") == def_ek), 0)
                e_meta = st.selectbox("Modelo de E-mail:", emails_disp, index=idx_e, format_func=lambda x: f"{x['badge']} {x.get('id_sei','')} — {x.get('nome','')}")
                raw_e = _cached_read_text(creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, e_meta["escopo_resolvido"], e_meta["arquivo"], e_meta.get("uf_resolvida", ""))
                assunto, corpo = render_email_from_text(raw_e, base_ctx)
                st.text_input("Destinatários (Copiar)", value=inc.get("emails_empresa", ""))
                st.text_input("Assunto (Copiar)", value=assunto)
                st.text_area("Corpo do E-mail", value=corpo, height=310)
                if e_meta["escopo_resolvido"] == "biblioteca_nacional" and perms["concluir_arquivar"]:
                    if st.button(f"📋 Clonar e-mail '{e_meta['chave']}' para {uf_ativa}", key="btn_clone_email"):
                        ok_cl, msg_cl, _ = lib_store.clone_template_to_unit(e_meta, uf_ativa, unit_cfg, "email", email_logado)
                        if ok_cl:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = msg_cl
                            st.rerun()
                        else:
                            st.error(msg_cl)

        with col_d:
            st.markdown("### 📄 Documento SEI (HTML CKEditor)")
            docs_sem_m15 = [d for d in docs_disp if d.get("codigo") != "M15"]
            if docs_sem_m15:
                def_dc = fluxo["despachos"][0] if fluxo.get("despachos") else "M13"
                idx_d = next((i for i, x in enumerate(docs_sem_m15) if x.get("codigo") == def_dc), 0)
                d_meta = st.selectbox("Modelo SEI:", docs_sem_m15, index=idx_d, format_func=lambda x: f"{x['badge']} {x['codigo']} ({x.get('id_sei','')}) — {x.get('titulo','')}")
                raw_h = _cached_read_text(creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, d_meta["escopo_resolvido"], d_meta["arquivo"], d_meta.get("uf_resolvida", ""))
                if d_meta.get("codigo") == "M16a":
                    mot_m16a = st.selectbox(
                        "Motivo do Despacho Simplificado (M16a):",
                        MOTIVOS_DESPACHO_M16A,
                        format_func=lambda x: x[1],
                        key="sel_motivo_m16a",
                    )
                    html_out = render_despacho_simplificado_m16a(mot_m16a[0], base_ctx, raw_template_padrao=raw_h)
                else:
                    html_out = render_html_from_text(raw_h, base_ctx)
                st.download_button(
                    "⬇️ Baixar HTML pronto para o SEI",
                    data=html_out.encode("utf-8"),
                    file_name=f"{d_meta['codigo']}_{base_ctx['processo_sei'].replace('/', '_')}.html",
                    mime="text/html",
                    use_container_width=True,
                )
                if d_meta["escopo_resolvido"] == "biblioteca_nacional" and perms["concluir_arquivar"]:
                    if st.button(f"📋 Clonar '{d_meta['codigo']}' para {uf_ativa}", key="btn_clone_doc"):
                        ok_cl, msg_cl, _ = lib_store.clone_template_to_unit(d_meta, uf_ativa, unit_cfg, "sei", email_logado)
                        if ok_cl:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = msg_cl
                            st.rerun()
                        else:
                            st.error(msg_cl)
                with st.expander("Pré-visualização renderizada", expanded=True):
                    st.markdown(html_out, unsafe_allow_html=True)
                with st.expander("Código-fonte HTML"):
                    st.code(html_out, language="html")

    st.divider()
    st.markdown("### 🤖 Pacote de Auditoria para Microsoft Copilot Corporativo (Escudo Verde EDP)")
    st.text_area(
        "Prompt estruturado (Ctrl+A → Ctrl+C no Copilot @ibama.gov.br)",
        value=build_copilot_prompt_analise(inc, risk, emp_db, parsed.get("alertas_auditoria", []), parsed.get("texto_bruto_resumo", "")),
        height=190,
    )

# === TAB 4: LAUDO MODULAR (LIVE HISTORY DO SHAREPOINT / SQLITE) ===
with tab4:
    st.subheader("Construtor Modular de Laudos / Pareceres (Opt-In por Produto e Bacia)")
    bacias_list = lib_store.list_laudo_blocks_merged(uf_ativa, unit_cfg, tipo_bloco="bacia")
    prods_list = lib_store.list_laudo_blocks_merged(uf_ativa, unit_cfg, tipo_bloco="produto")
    inc = st.session_state.get("current_inc", {})

    if not bacias_list or not prods_list:
        st.warning("Biblioteca de blocos não localizada. Conecte `URL_FLOW_ARQUIVOS` ou aponte `SIGEAC_DATA_DIR` para `SIGEAC`.")
    else:
        c1, c2 = st.columns(2)
        with c1:
            b_meta = st.selectbox("Bloco de Bacia / Bioma (2.1 e 2.7):", bacias_list, format_func=lambda x: f"{x['badge']} {x.get('nome', x['id'])}")
            opts_p = prods_list + ([{"uid": "__NEW__", "nome": "+ Cadastrar Novo Produto na Unidade", "badge": ""}] if perms["laudo_modular"] else [])
            p_meta = st.selectbox("Bloco de Produto (2.2, 2.3, 2.4, 2.6 e Sanções):", opts_p, format_func=lambda x: f"{x['badge']} {x.get('nome', x.get('id',''))}".strip())
        with c2:
            cnpj_laudo = st.text_input("Filtrar série histórica (Item 2.5) pelo CNPJ:", value=inc.get("cnpj", ""))

        if b_meta.get("bacia") and inc.get("bacia") and b_meta["bacia"].lower() != inc["bacia"].lower():
            st.error(f"⚠️ **Divergência de Bacia:** incidente marcado em **{inc['bacia']}**, bloco selecionado é **{b_meta['bacia']}**.")
        if b_meta.get("aviso_contexto"):
            st.warning(f"📍 **Nota da Bacia ({b_meta['badge']}):** {b_meta['aviso_contexto']}")

        if p_meta["uid"] == "__NEW__":
            novo_nome = st.text_input("Nome do Novo Produto:")
            nova_classe = st.selectbox("Classe Lei 9.966/2000:", ["A", "B", "C", "D", "OS"])
            fispq_txt = st.text_area("Cole o texto da FDS/FISPQ (Seções 2, 9 e 12) para prompt do Copilot:", height=100)
            if fispq_txt and novo_nome:
                st.text_area("Prompt Copilot:", value=build_copilot_prompt_novo_produto_laudo(novo_nome, fispq_txt), height=150)
            b_tipo = st.text_area("HTML 2.2 Tipo de Produto:", value="<p class='Texto_Justificado'></p>")
            b_int = st.text_area("HTML 2.3 Interação Marinha:", value="<p class='Texto_Justificado'></p>")
            b_disp = st.text_area("HTML 2.4 Dispersão:", value="<p class='Texto_Justificado'></p>")
            b_dim = st.text_area("HTML 2.6 Dimensão do Dano:", value="<p class='Texto_Justificado'></p>")
            ref_meta = st.selectbox("Clonar Sanções/Legislação de:", prods_list, format_func=lambda x: f"{x['badge']} {x.get('nome')}")
            if st.button(f"💾 Salvar Novo Produto em unidades/{uf_ativa}/blocos_local/", type="primary"):
                if not novo_nome.strip():
                    st.warning("Informe o nome do produto.")
                else:
                    ref_data = _cached_read_json(creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, ref_meta["escopo_resolvido"], ref_meta["arquivo"], ref_meta.get("uf_resolvida", ""))
                    ok_sv, msg_sv = lib_store.save_new_product_block_to_unit(
                        novo_nome.strip(),
                        {
                            "classe_9966": nova_classe,
                            "oleoso": "Oleoso" if nova_classe == "A" else "Não Oleoso",
                            "parecer_ref": "Conforme FDS nos autos",
                            "tipo_produto": b_tipo,
                            "interacao_marinha": b_int,
                            "dispersao": b_disp,
                            "dimensao_dano": b_dim,
                            "sancoes_cabiveis": ref_data.get("sancoes_cabiveis", ""),
                            "legislacao_aplicavel": ref_data.get("legislacao_aplicavel", ""),
                            "referencias": ref_data.get("referencias", ""),
                        },
                        uf_ativa, unit_cfg, email_logado,
                    )
                    if ok_sv:
                        _cached_camada_config.clear()
                        st.session_state["_sigeac_toast"] = msg_sv
                        st.rerun()
                    else:
                        st.error(msg_sv)
        else:
            if p_meta.get("aviso_contexto"):
                st.warning(f"🧪 **Nota do Produto:** {p_meta['aviso_contexto']}")
            b_blk = _cached_read_json(creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, b_meta["escopo_resolvido"], b_meta["arquivo"], b_meta.get("uf_resolvida", ""))
            p_blk = _cached_read_json(creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, p_meta["escopo_resolvido"], p_meta["arquivo"], p_meta.get("uf_resolvida", ""))
            m15_meta = next((d for d in lib_store.list_templates_merged(uf_ativa, unit_cfg, tipo="sei") if d.get("codigo") == "M15"), None)
            m15_raw = _cached_read_text(creds.get("url_arquivos", ""), creds.get("webhook_key", ""), usar_sp_arq, m15_meta["escopo_resolvido"], m15_meta["arquivo"], m15_meta.get("uf_resolvida", "")) if m15_meta else ""

            hist_html = build_bacia_history_table_html(df_incidentes_vivo, cnpj=cnpj_laudo, bacia=b_meta.get("bacia", ""))
            laudo_ctx = {
                **inc,
                "uf_unidade": unit_cfg["uf"],
                "sigla_unidade": sigla_unid,
                "produto": p_meta.get("nome", ""),
                "classe_9966": p_blk.get("classe_9966", ""),
                "parecer_ref": p_blk.get("parecer_ref", ""),
                "bacia": b_meta.get("bacia", b_meta.get("nome", "")),
                "lat": inc.get("lat_dec", ""),
                "lon": inc.get("lon_dec", ""),
                "alerta_agua_oleosa": bool(inc.get("sinal_agua_oleosa")),
                "bloco_atributos_biologicos": b_blk.get("atributos_biologicos", ""),
                "bloco_reparacao_danos": b_blk.get("reparacao_danos", ""),
                "bloco_tipo_produto": p_blk.get("tipo_produto", ""),
                "bloco_interacao_marinha": p_blk.get("interacao_marinha", ""),
                "bloco_dispersao": p_blk.get("dispersao", ""),
                "bloco_dimensao_dano": p_blk.get("dimensao_dano", ""),
                "bloco_sancoes": p_blk.get("sancoes_cabiveis", ""),
                "bloco_legislacao": p_blk.get("legislacao_aplicavel", ""),
                "bloco_referencias": p_blk.get("referencias", ""),
                "tabela_historico_bacia": hist_html,
            }
            laudo_html = render_html_from_text(m15_raw, laudo_ctx)
            cb1, cb2, cb3 = st.columns(3)
            cb1.download_button("⬇️ Baixar Laudo Modular (HTML SEI)", data=laudo_html.encode("utf-8"), file_name=f"Laudo_Modular_{p_meta['id']}.html", mime="text/html", type="primary", use_container_width=True)
            if p_meta["escopo_resolvido"] == "biblioteca_nacional" and perms["laudo_modular"]:
                if cb2.button(f"📋 Clonar Produto p/ {uf_ativa}", use_container_width=True, key="btn_clone_prod"):
                    ok_cp, msg_cp = lib_store.clone_block_to_unit(p_meta, uf_ativa, unit_cfg, "produto", email_logado)
                    if ok_cp:
                        _cached_camada_config.clear()
                        st.session_state["_sigeac_toast"] = msg_cp
                        st.rerun()
                    else:
                        st.error(msg_cp)
            if b_meta["escopo_resolvido"] == "biblioteca_nacional" and perms["laudo_modular"]:
                if cb3.button(f"📋 Clonar Bacia p/ {uf_ativa}", use_container_width=True, key="btn_clone_bacia"):
                    ok_cb, msg_cb = lib_store.clone_block_to_unit(b_meta, uf_ativa, unit_cfg, "bacia", email_logado)
                    if ok_cb:
                        _cached_camada_config.clear()
                        st.session_state["_sigeac_toast"] = msg_cb
                        st.rerun()
                    else:
                        st.error(msg_cb)
            with st.expander("Pré-visualizar Laudo Modular", expanded=True):
                st.markdown(laudo_html, unsafe_allow_html=True)

# === TAB 5: KPIs DE TRAMITAÇÃO, SLA, MAPA, METAS GDAEM & EXPORTAÇÃO SOB DEMANDA ===
with tab5:
    st.subheader("KPIs de Tramitação, SLA, Mapa, Metas GDAEM & Exportação por Período")
    df_inc = df_incidentes_vivo.copy()
    if df_inc.empty:
        st.info("Base vazia. Carregue os dados sintéticos na aba **6. Biblioteca & Catálogos** ou importe `SIGEAC_Incidentes_CargaInicial.xlsx` no SharePoint.")
    else:
        df_inc["dt_inc"] = pd.to_datetime(df_inc["data_incidente"], errors="coerce")
        df_inc["dt_dil"] = pd.to_datetime(df_inc["data_1a_diligencia"], errors="coerce")
        p_sla1 = int(gov_cfg.get("prazo_1a_diligencia_dias", 30))
        p_sla2 = int(gov_cfg.get("prazo_valvula_escape_dias", 45))
        abertos = df_inc[~df_inc["estado_investigacao"].isin(["5.Arquivado", "6.OEMA/Arquivamento Direto"])]
        est2 = df_inc[df_inc["estado_investigacao"] == "2.Investigação Iniciada"].copy()
        est2["dias_sem_resposta"] = (pd.Timestamp.today() - est2["dt_dil"]).dt.days
        vencidos_30 = est2[est2["dias_sem_resposta"] > p_sla1]
        valvula_45 = est2[est2["dias_sem_resposta"] > p_sla2]

        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("Total de Registros", len(df_inc))
        k2.metric("Processos em Aberto", len(abertos))
        k3.metric(f"Reiteração (> {p_sla1}d)", len(vencidos_30), delta_color="inverse")
        k4.metric(f"Válvula Escape (> {p_sla2}d)", len(valvula_45), delta_color="inverse")
        k5.metric("Aguardando Análise (Est. 3)", int((df_inc["estado_investigacao"] == "3.Relatório Recebido").sum()))

        sub_kpi, sub_sla, sub_map, sub_met, sub_exp = st.tabs([
            "⚡ KPIs de Tramitação",
            "🚨 Funil & Fila SLA",
            "🗺️ Mapa de Ocorrências",
            "🎯 Metas Individuais (GDAEM)",
            "📊 Resumo do Período (Excel)",
        ])

        with sub_kpi:
            kpis = compute_kpis_tramitacao(df_inc, prazo_sla1=p_sla1, prazo_sla2=p_sla2)

            def _fmt_d(st_d):
                return f"{st_d['mediana']} d" if st_d["mediana"] is not None else "—"

            def _fmt_sub(st_d, extra=""):
                if st_d["n"] == 0:
                    return "Sem datas suficientes"
                base = f"Média: {st_d['media']}d · n={st_d['n']}"
                return f"{base} · {extra}" if extra else base

            st.markdown("##### Velocidade do Fluxo (Mediana em dias corridos)")
            tk1, tk2, tk3, tk4 = st.columns(4)
            tri = kpis["triagem_interna"]
            esp = kpis["espera_externa"]
            ins = kpis["instrucao"]
            cic = kpis["ciclo_total"]
            tk1.metric("Triagem Interna (Rem. → 1ª Dil.)", _fmt_d(tri), _fmt_sub(tri, f"{tri['pct_no_prazo']}% ≤ 5d" if tri["pct_no_prazo"] is not None else ""))
            tk2.metric(f"Espera Externa (Dil. → Relatório)", _fmt_d(esp), _fmt_sub(esp, f"{esp['pct_no_prazo']}% ≤ {p_sla1}d" if esp["pct_no_prazo"] is not None else ""))
            tk3.metric("Instrução Técnica (→ Doc Final)", _fmt_d(ins), _fmt_sub(ins))
            tk4.metric("Ciclo Total (Rem. → Arq.)", _fmt_d(cic), _fmt_sub(cic))

            cp1, cp2, cp3 = st.columns(3)
            cp1.metric("Ciclo — Prioritários", _fmt_d(kpis["ciclo_prioritario"]), _fmt_sub(kpis["ciclo_prioritario"]))
            cp2.metric("Ciclo — Não Prioritários", _fmt_d(kpis["ciclo_nao_prioritario"]), _fmt_sub(kpis["ciclo_nao_prioritario"]))
            cp3.metric("Intervalo Incidente → Remessa", _fmt_d(kpis["atraso_comunicacao"]), _fmt_sub(kpis["atraso_comunicacao"]))

            st.markdown("---")
            ca1, ca2 = st.columns(2)
            with ca1:
                st.markdown("##### Envelhecimento do Estoque Aberto (Backlog Aging)")
                if not kpis["aging_backlog"].empty:
                    st.bar_chart(kpis["aging_backlog"].set_index("Faixa"))
                st.markdown("##### Ranking de Produtos & Volumes *(ex-Consolidação_Prod)*")
                st.dataframe(kpis["ranking_produtos"], use_container_width=True, hide_index=True, height=280)
            with ca2:
                st.markdown("##### Resposta & SLA por Empresa *(insumo DILIC)*")
                st.dataframe(kpis["desempenho_empresas"], use_container_width=True, hide_index=True, height=340)

        with sub_sla:
            g1, g2 = st.columns(2)
            g1.markdown("##### Funil por Estado")
            g1.bar_chart(df_inc["estado_investigacao"].value_counts())
            g2.markdown("##### Origem (Top 8)")
            g2.bar_chart(df_inc["origem"].value_counts().head(8))
            st.markdown(f"##### Fila de Reiteração (> {p_sla1} dias sem resposta)")
            cols_fila = [c for c in ["id_incidente", "processo_tramitacao_sei", "nro_siema", "origem", "empresa", "prioridade", "data_1a_diligencia", "dias_sem_resposta"] if c in vencidos_30.columns]
            st.dataframe(
                vencidos_30[cols_fila].sort_values("dias_sem_resposta", ascending=False),
                use_container_width=True, height=280,
            )

        with sub_map:
            fig_m = construir_mapa_incidentes_plotly(df_inc)
            if fig_m is not None:
                st.plotly_chart(fig_m, use_container_width=True)
            else:
                st.info("Sem coordenadas válidas na faixa geográfica do Brasil.")

        with sub_met:
            mc1, mc2 = st.columns(2)
            dt_mi = mc1.date_input("Início Período Avaliativo", value=date.fromisoformat(str(gov_cfg.get("periodo_meta_inicio", "2026-06-01"))))
            dt_mf = mc2.date_input("Fim Período Avaliativo", value=date.fromisoformat(str(gov_cfg.get("periodo_meta_fim", "2027-05-31"))))
            mf1, mf2 = st.columns(2)
            lgpd_met = mf1.checkbox("Mascarar nomes (LGPD)", value=False, key="chk_lgpd_met")
            excl_oema_m2 = mf2.checkbox("Excluir competência OEMA (6.OEMA/Arquivamento Direto) da Meta 2", value=True, key="chk_excl_oema_m2")
            metas = compute_metas_gdaem(
                df_inc, df_autuacoes_vivo, dt_mi.isoformat(), dt_mf.isoformat(),
                float(gov_cfg.get("peso_dias_prio", 2.0)), float(gov_cfg.get("peso_dias_nao_prio", 0.5)),
                excluir_oema_meta2=excl_oema_m2,
            )
            mt1, mt2, mt3 = st.columns(3)
            dm1, dm2, dai = metas["meta1"].copy(), metas["meta2"].copy(), metas["autos"].copy()
            if lgpd_met:
                if not dm1.empty: dm1["Servidor"] = dm1["Servidor"].apply(lambda x: mascarar_nome_servidor_lgpd(x, sigla_unid))
                if not dm2.empty: dm2["Servidor"] = dm2["Servidor"].apply(lambda x: mascarar_nome_servidor_lgpd(x, sigla_unid))
                if not dai.empty: dai["Fiscal"] = dai["Fiscal"].apply(lambda x: mascarar_nome_servidor_lgpd(x, sigla_unid))
            mt1.markdown("**Meta 1 — 1ªs Diligências**")
            mt1.dataframe(dm1, use_container_width=True, hide_index=True)
            mt2.markdown("**Meta 2 — Docs Finais**")
            mt2.dataframe(dm2, use_container_width=True, hide_index=True)
            mt3.markdown("**Autos de Infração**")
            mt3.dataframe(dai, use_container_width=True, hide_index=True)

        with sub_exp:
            st.caption("Substitui o antigo Relatório Trimestral fixo: gere sob demanda um resumo consolidado (Ocorrências + KPIs de Tramitação) para qualquer período.")
            rc1, rc2, rc3 = st.columns(3)
            d_ini = rc1.date_input("Data Início", value=date.today() - timedelta(days=90))
            d_fim = rc2.date_input("Data Fim", value=date.today())
            lgpd_tri = rc3.checkbox("Ocultar parcialmente nomes (LGPD)", value=True, key="chk_lgpd_tri")
            df_per = df_inc[df_inc["dt_inc"].between(pd.Timestamp(d_ini), pd.Timestamp(d_fim))].copy()
            kpis_per = compute_kpis_tramitacao(df_per, prazo_sla1=p_sla1, prazo_sla2=p_sla2)

            df_per["Descricao_Resumo"] = (
                df_per["processo_tramitacao_sei"].fillna("") + ", Siema: " + df_per["nro_siema"].fillna("")
                + ", Ocorrido em " + df_per["dt_inc"].dt.strftime("%d/%m/%y").fillna("-")
                + ", Origem: " + df_per["origem"].fillna("")
                + ", Ambiente: " + df_per["ambiente_sensivel"].fillna("")
                + ", " + df_per["estado_investigacao"].fillna("")
            )
            df_per["Responsavel_Exib"] = df_per["servidor_responsavel"].apply(lambda x: mascarar_nome_servidor_lgpd(x, sigla_unid)) if lgpd_tri else df_per["servidor_responsavel"]

            df_resumo_kpi = pd.DataFrame([
                {"Indicador": "Período selecionado", "Valor": f"{d_ini} a {d_fim}"},
                {"Indicador": "Ocorrências no período", "Valor": len(df_per)},
                {"Indicador": "Triagem Interna (mediana / média dias)", "Valor": f"{kpis_per['triagem_interna']['mediana']} / {kpis_per['triagem_interna']['media']}"},
                {"Indicador": "Espera Externa (mediana / média dias)", "Valor": f"{kpis_per['espera_externa']['mediana']} / {kpis_per['espera_externa']['media']}"},
                {"Indicador": "Instrução Técnica (mediana / média dias)", "Valor": f"{kpis_per['instrucao']['mediana']} / {kpis_per['instrucao']['media']}"},
                {"Indicador": "Ciclo Total (mediana / média dias)", "Valor": f"{kpis_per['ciclo_total']['mediana']} / {kpis_per['ciclo_total']['media']}"},
            ])

            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                df_resumo_kpi.to_excel(writer, sheet_name="Resumo_KPIs", index=False)
                df_per[["id_incidente", "nro_siema", "Descricao_Resumo", "licenciamento", "prioridade", "empresa", "municipio", "Responsavel_Exib"]].to_excel(writer, sheet_name="Ocorrencias", index=False)
                kpis_per["ranking_produtos"].to_excel(writer, sheet_name="Produtos_Ranking", index=False)
                kpis_per["desempenho_empresas"].to_excel(writer, sheet_name="Empresas_SLA", index=False)

            st.download_button(
                f"⬇️ Gerar Resumo do Período ({len(df_per)} ocorrências — Excel 4 abas)",
                data=buf.getvalue(),
                file_name=f"SIGEAC_Resumo_{sigla_unid}_{d_ini}_{d_fim}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                type="primary",
            )

# === TAB 6: BIBLIOTECA NACIONAL, CATÁLOGOS & EDIÇÃO POR LINHA ===
with tab6:
    st.subheader("Biblioteca Técnica de Referência (Opt-In) & Catálogos Editáveis")
    st.caption(f"Base ativa: **{'SharePoint (SIGEAC_Incidentes)' if usar_sp_inc else 'SQLite Local'}** · Modelos: **{lib_store.modo_fonte}** · Unidade: **{sigla_unid}**")
    if (not usar_sp_inc) and perms["administrar_config"] and st.button("🧪 Carregar 5 registros sintéticos de demonstração (Seed Demo)"):
        from scripts.seed_demo import seed_demo
        n = seed_demo(DEFAULT_DB_PATH)
        st.session_state["_sigeac_toast"] = f"{n} registros fictícios adicionados!"
        st.rerun()

    t_b1, t_b_pc, t_b_ec, t_b2, t_b3, t_b4, t_b5, t_b_adm = st.tabs([
        "Índice da Biblioteca Nacional",
        f"Produtos {uf_ativa} (Cadastrar/Editar)",
        f"Empresas {uf_ativa} (Cadastrar/Editar)",
        "Licenças Federais (Editar)",
        f"Vocabulário {uf_ativa} (Editar)",
        f"Jurisdições ({uf_ativa})",
        "ONU / GHS (GitHub)",
        "🛠️ Manutenção & Recálculo",
    ])

    with t_b1:
        st.markdown("**Blocos de Produto:**")
        st.dataframe(pd.DataFrame(cat_nac.get("blocos_produto") or []), use_container_width=True, hide_index=True)
        st.markdown("**Blocos de Bacia / Bioma:**")
        st.dataframe(pd.DataFrame(cat_nac.get("blocos_bacia") or []), use_container_width=True, hide_index=True)
        st.markdown("**Templates Federais (E-mail e SEI):**")
        st.dataframe(pd.DataFrame((cat_nac.get("templates_email") or []) + (cat_nac.get("templates_sei") or [])), use_container_width=True, hide_index=True)


    with t_b_pc:
        st.caption(f"Catálogo ativo de **`unidades/{uf_ativa}/produtos_catalogo.json`** ({len(prods_cat_json or [])} produtos) — substitui a antiga aba *Prods. Nomes Com.* do Excel.")
        pc_f1, pc_f2 = st.columns([2, 1])
        pc_busca = pc_f1.text_input("🔎 Buscar produto:", placeholder="Ex.: Diesel, Erifon, Ácido...", key="pc_busca")
        pc_st_flt = pc_f2.selectbox("Filtrar Status Lei 9.966:", ["Todos", "Definitiva", "Provisória", "Pendente / N/A"], key="pc_st_flt")

        df_pc = pd.DataFrame(prods_cat_json) if prods_cat_json else pd.DataFrame(columns=[
            "nome_comercial", "ambito", "oleoso", "classe_9966", "status_9966",
            "nocividade_pura", "nocividade_diluida", "fispq_sei", "data_revisao",
            "laudo_sei", "data_laudo", "nro_onu", "classe_onu", "frases_ghs", "observacao",
        ])
        if not df_pc.empty:
            df_pc["_orig_idx"] = df_pc.index
            if pc_busca.strip():
                q_pc = pc_busca.strip().lower()
                df_pc = df_pc[df_pc["nome_comercial"].fillna("").astype(str).str.lower().str.contains(q_pc, regex=False)]
            if pc_st_flt != "Todos":
                df_pc = df_pc[df_pc["status_9966"].fillna("").astype(str) == pc_st_flt]

        cols_pc_show = [c for c in ["nome_comercial", "status_9966", "classe_9966", "nocividade_pura", "oleoso", "nro_onu", "classe_onu", "frases_ghs", "fispq_sei", "laudo_sei", "observacao"] if c in df_pc.columns]
        ev_pc = st.dataframe(df_pc[cols_pc_show].reset_index(drop=True), use_container_width=True, hide_index=True, height=280, on_select="rerun", selection_mode="single-row", key="tbl_pc_edit")

        pc_col_ed, pc_col_new = st.columns(2)
        with pc_col_ed:
            if ev_pc and getattr(ev_pc, "selection", None) and ev_pc.selection.rows and not df_pc.empty:
                sel_pos = ev_pc.selection.rows[0]
                orig_i = int(df_pc.iloc[sel_pos]["_orig_idx"])
                p_cur = dict(prods_cat_json[orig_i])
                with st.form(f"form_pc_ed_{orig_i}", border=True):
                    st.markdown(f"**Editando:** {p_cur.get('nome_comercial','')}")
                    ep_nome = st.text_input("Nome Comercial:", value=str(p_cur.get("nome_comercial") or ""))
                    ep_amb = st.selectbox("Âmbito:", ["Offshore / Geral", "Terrestre", "Ambos"], index=["Offshore / Geral", "Terrestre", "Ambos"].index(p_cur.get("ambito", "Offshore / Geral")) if p_cur.get("ambito") in ["Offshore / Geral", "Terrestre", "Ambos"] else 0)
                    ep_ole = st.selectbox("Oleoso / Não Oleoso:", ["", "Oleoso", "Não Oleoso", "Não se Aplica", "Sem Informação"], index=["", "Oleoso", "Não Oleoso", "Não se Aplica", "Sem Informação"].index(p_cur.get("oleoso", "")) if p_cur.get("oleoso", "") in ["", "Oleoso", "Não Oleoso", "Não se Aplica", "Sem Informação"] else 0)
                    ep_st = st.selectbox("Status Lei 9.966:", ["Definitiva", "Provisória", "Pendente / N/A"], index=["Definitiva", "Provisória", "Pendente / N/A"].index(p_cur.get("status_9966", "Provisória")) if p_cur.get("status_9966") in ["Definitiva", "Provisória", "Pendente / N/A"] else 1)
                    ep_cls = st.selectbox("Classe 9.966 (Definitiva):", ["", "A", "B", "C", "D", "OS"], index=["", "A", "B", "C", "D", "OS"].index(p_cur.get("classe_9966", "")) if p_cur.get("classe_9966", "") in ["", "A", "B", "C", "D", "OS"] else 0)
                    ep_noc = st.text_input("Nocividade (Forma Pura):", value=str(p_cur.get("nocividade_pura") or ""))
                    ep_onu = st.text_input("Nº ONU (Terrestre):", value=str(p_cur.get("nro_onu") or ""))
                    ep_cls_onu = st.text_input("Classe de Risco / Classe ONU (Terrestre):", value=str(p_cur.get("classe_onu") or ""), placeholder="Ex.: 3, 2.3, 6.1, 8")
                    ep_ghs = st.text_input("Frases GHS:", value=str(p_cur.get("frases_ghs") or ""))
                    ep_fispq = st.text_input("FISPQ / FDS (SEI):", value=str(p_cur.get("fispq_sei") or ""))
                    ep_laudo = st.text_input("Laudo / Parecer (SEI):", value=str(p_cur.get("laudo_sei") or ""))
                    ep_obs = st.text_area("Observação:", value=str(p_cur.get("observacao") or ""), height=65)
                    if st.form_submit_button("💾 Salvar Alteração", type="primary", disabled=not perms["concluir_arquivar"]):
                        lista_upd = [dict(x) for x in prods_cat_json]
                        lista_upd[orig_i].update({
                            "nome_comercial": ep_nome.strip(), "ambito": ep_amb, "oleoso": ep_ole,
                            "status_9966": ep_st, "classe_9966": (ep_cls if ep_st == "Definitiva" else ""),
                            "nocividade_pura": ep_noc.strip(), "nro_onu": ep_onu.strip(),
                            "classe_onu": ep_cls_onu.strip(),
                            "frases_ghs": ep_ghs.strip(), "fispq_sei": ep_fispq.strip(),
                            "laudo_sei": ep_laudo.strip(), "observacao": ep_obs.strip(),
                        })
                        ok_pu, msg_pu = lib_store.save_unit_produtos_catalogo(uf_ativa, lista_upd, email_logado)
                        if ok_pu:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = f"Produto '{ep_nome.strip()}' atualizado!"
                            st.rerun()
                        else:
                            st.error(msg_pu)
            else:
                st.info("Clique em qualquer produto na tabela acima para editar.")

        with pc_col_new:
            with st.form("form_pc_new", border=True):
                st.markdown("**➕ Cadastrar Novo Produto**")
                np_nome = st.text_input("Nome Comercial:*")
                np_amb = st.selectbox("Âmbito:", ["Offshore / Geral", "Terrestre", "Ambos"], key="np_amb")
                np_ole = st.selectbox("Oleoso / Não Oleoso:", ["Oleoso", "Não Oleoso", "Não se Aplica", "Sem Informação"], key="np_ole")
                np_st = st.selectbox("Status Lei 9.966:", ["Provisória", "Definitiva", "Pendente / N/A"], key="np_st")
                np_cls = st.selectbox("Classe 9.966 (se Definitiva):", ["", "A", "B", "C", "D", "OS"], key="np_cls")
                np_noc = st.selectbox(
                    "Nocividade (Forma Pura / Provisória):",
                    [
                        "Nociva - Não Bioacumulativa", "Nociva - Bioacumulativa",
                        "Não Nociva - Não Bioacumulativa", "Não Nociva - Bioacumulativa",
                        "A", "B", "C", "D", "OS", "Não Perigoso", "Inconclusivo", "Sem Informação", "Não se Aplica",
                    ],
                    key="np_noc",
                )
                np_onu = st.text_input("Nº ONU (Terrestre, opcional):", key="np_onu")
                np_cls_onu = st.text_input("Classe de Risco / Classe ONU (Terrestre, opcional):", placeholder="Ex.: 3, 2.3, 6.1, 8", key="np_cls_onu")
                np_ghs = st.text_input("Frases GHS (opcional):", key="np_ghs")
                np_fispq = st.text_input("FISPQ / FDS (SEI, opcional):", key="np_fispq")
                np_obs = st.text_area("Observação / Parecer:", height=65, key="np_obs")
                if st.form_submit_button("➕ Adicionar ao Catálogo", type="primary", disabled=not perms["concluir_arquivar"]):
                    if not np_nome.strip():
                        st.warning("Informe o Nome Comercial.")
                    elif any(str(x.get("nome_comercial") or "").strip().lower() == np_nome.strip().lower() for x in (prods_cat_json or [])):
                        st.warning("Produto já cadastrado.")
                    else:
                        novo_item = {
                            "nome_comercial": np_nome.strip(), "ambito": np_amb, "oleoso": np_ole,
                            "classe_9966": (np_cls if np_st == "Definitiva" else ""),
                            "status_9966": np_st,
                            "nocividade_pura": (np_cls if (np_st == "Definitiva" and np_cls) else np_noc),
                            "nocividade_diluida": "", "fispq_sei": np_fispq.strip(),
                            "data_revisao": "", "laudo_sei": "", "data_laudo": "",
                            "nro_onu": np_onu.strip(), "classe_onu": np_cls_onu.strip(), "frases_ghs": np_ghs.strip(),
                            "observacao": np_obs.strip(),
                        }
                        ok_pn, msg_pn = lib_store.save_unit_produtos_catalogo(uf_ativa, list(prods_cat_json or []) + [novo_item], email_logado)
                        if ok_pn:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = f"Produto '{np_nome.strip()}' adicionado!"
                            st.rerun()
                        else:
                            st.error(msg_pn)


    with t_b_ec:
        st.caption(f"Catálogo local de empresas em **`unidades/{uf_ativa}/empresas_catalogo.json`** ({len(emps_cat_json or [])} registro(s)) — complementa as Licenças Federais.")
        ec_f1, ec_f2 = st.columns([3, 1.2])
        ec_busca = ec_f1.text_input("🔎 Buscar empresa ou CNPJ:", placeholder="Ex.: Rumo, Petrobras, 02.502...", key="ec_busca")
        if perms["criar_triagem"] and ec_f2.button("🏢 + Cadastrar Empresa", use_container_width=True, key="btn_t6_nova_emp"):
            _modal_cadastrar_empresa()

        df_ec = pd.DataFrame(emps_cat_json) if emps_cat_json else pd.DataFrame(columns=[
            "cnpj", "empresa", "licenciamento", "tipologia", "emails", "nro_lo", "processo_lo", "prazo_relatorio_dias", "status"
        ])
        if not df_ec.empty:
            df_ec["_orig_idx"] = df_ec.index
            if ec_busca.strip():
                q_ec = ec_busca.strip().lower()
                df_ec = df_ec[
                    df_ec["empresa"].fillna("").astype(str).str.lower().str.contains(q_ec, regex=False)
                    | df_ec["cnpj"].fillna("").astype(str).str.lower().str.contains(q_ec, regex=False)
                ]
        cols_ec_show = [c for c in ["cnpj", "empresa", "licenciamento", "tipologia", "emails", "nro_lo", "prazo_relatorio_dias", "status"] if c in df_ec.columns]
        ev_ec = st.dataframe(df_ec[cols_ec_show].reset_index(drop=True), use_container_width=True, hide_index=True, height=260, on_select="rerun", selection_mode="single-row", key="tbl_ec_edit")
        if ev_ec and getattr(ev_ec, "selection", None) and ev_ec.selection.rows and not df_ec.empty:
            e_pos = ev_ec.selection.rows[0]
            e_orig_i = int(df_ec.iloc[e_pos]["_orig_idx"])
            e_cur = dict(emps_cat_json[e_orig_i])
            with st.form(f"form_ec_ed_{e_orig_i}", border=True):
                st.markdown(f"**Editando Empresa:** `{e_cur.get('cnpj','')}` — {e_cur.get('empresa','')}")
                ec1, ec2 = st.columns(2)
                ee_emp = ec1.text_input("Empresa:", value=str(e_cur.get("empresa") or ""))
                ee_cnpj = ec2.text_input("CNPJ:", value=str(e_cur.get("cnpj") or ""))
                lic_o_e = ["Federal", "Estadual", "Municipal"]
                ee_lic = ec1.selectbox("Licenciamento:", lic_o_e, index=lic_o_e.index(e_cur.get("licenciamento", "Federal")) if e_cur.get("licenciamento") in lic_o_e else 0)
                ee_tip = ec2.text_input("Tipologia:", value=str(e_cur.get("tipologia") or ""))
                ee_em = st.text_input("E-mails:", value=str(e_cur.get("emails") or ""))
                ee_lo = ec1.text_input("Nº LO:", value=str(e_cur.get("nro_lo") or ""))
                ee_plo = ec2.text_input("Processo LO:", value=str(e_cur.get("processo_lo") or ""))
                ee_prz = st.number_input("Prazo Relatório (dias):", value=int(pd.to_numeric(e_cur.get("prazo_relatorio_dias"), errors="coerce") or 30), min_value=1)
                if st.form_submit_button("💾 Salvar Alteração de Empresa", type="primary", disabled=not perms["concluir_arquivar"]):
                    lst_e_upd = [dict(x) for x in emps_cat_json]
                    lst_e_upd[e_orig_i].update({
                        "empresa": ee_emp.strip(), "cnpj": ee_cnpj.strip(), "licenciamento": ee_lic,
                        "tipologia": ee_tip.strip(), "emails": ee_em.strip(), "nro_lo": ee_lo.strip(),
                        "processo_lo": ee_plo.strip(), "prazo_relatorio_dias": int(ee_prz),
                    })
                    ok_eu, msg_eu = lib_store.save_unit_empresas_catalogo(uf_ativa, lst_e_upd, email_logado)
                    if ok_eu:
                        _cached_camada_config.clear()
                        st.session_state["_sigeac_toast"] = f"Empresa '{ee_emp.strip()}' atualizada!"
                        st.rerun()
                    else:
                        st.error(msg_eu)

    with t_b2:
        st.caption("Clique em qualquer linha da tabela para editar a licença/condicionante correspondente.")
        df_lic = pd.DataFrame(lics_nac) if lics_nac else pd.DataFrame(columns=["cnpj", "empresa", "tipologia", "nro_lo", "processo_lo", "cond_comunicacao", "cond_relatorio", "prazo_relatorio_dias", "status"])
        ev_lic = st.dataframe(df_lic, use_container_width=True, hide_index=True, height=280, on_select="rerun", selection_mode="single-row", key="tbl_lic_edit")
        if ev_lic and getattr(ev_lic, "selection", None) and ev_lic.selection.rows and not df_lic.empty:
            l_idx = ev_lic.selection.rows[0]
            l_row = df_lic.iloc[l_idx].to_dict()
            with st.form(f"form_lic_{l_idx}", border=True):
                st.markdown(f"**Editando Licença:** `{l_row.get('cnpj','')}` — {l_row.get('empresa','')}")
                lc1, lc2 = st.columns(2)
                n_emp = lc1.text_input("Empresa:", value=str(l_row.get("empresa") or ""))
                n_cnpj = lc2.text_input("CNPJ:", value=str(l_row.get("cnpj") or ""))
                n_lo = lc1.text_input("Nº LO:", value=str(l_row.get("nro_lo") or ""))
                n_plo = lc2.text_input("Processo LO:", value=str(l_row.get("processo_lo") or ""))
                n_tip = lc1.text_input("Tipologia:", value=str(l_row.get("tipologia") or ""))
                n_prz = lc2.number_input("Prazo Relatório (dias):", value=int(pd.to_numeric(l_row.get("prazo_relatorio_dias"), errors="coerce") or 30), min_value=1)
                n_com = st.text_area("Condicionante Comunicação:", value=str(l_row.get("cond_comunicacao") or ""), height=70)
                n_rel = st.text_area("Condicionante Relatório:", value=str(l_row.get("cond_relatorio") or ""), height=70)
                n_sta = st.text_input("Status:", value=str(l_row.get("status") or "Vigente"))
                if st.form_submit_button("💾 Salvar Alteração de Licença", type="primary"):
                    novas_lics = [dict(x) for x in lics_nac]
                    novas_lics[l_idx].update({
                        "empresa": n_emp, "cnpj": n_cnpj, "nro_lo": n_lo, "processo_lo": n_plo,
                        "tipologia": n_tip, "prazo_relatorio_dias": int(n_prz),
                        "cond_comunicacao": n_com, "cond_relatorio": n_rel, "status": n_sta,
                    })
                    json_lic_out = json.dumps(novas_lics, ensure_ascii=False, indent=2)
                    if perms["administrar_config"] and not usar_sp_arq:
                        ok_l, msg_l = lib_store.write_text("biblioteca_nacional", "licencas_federais.json", json_lic_out, usuario_email=email_logado, permitir_biblioteca_nacional=True)
                        if ok_l:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = msg_l
                            st.rerun()
                        else:
                            st.error(msg_l)
                    else:
                        st.info("Na camada `biblioteca_nacional/` via SharePoint, a escrita é bloqueada pelo webhook por segurança. Baixe o JSON atualizado e substitua manualmente em `Documentos/Aplicativos/SIGEAC/biblioteca_nacional/licencas_federais.json`.")
                        st.download_button("⬇️ Baixar licencas_federais.json atualizado", data=json_lic_out.encode("utf-8"), file_name="licencas_federais.json", mime="application/json")

    with t_b3:
        if not vocab_json:
            st.info("Nenhum `vocabulario.json` carregado para esta UF.")
        else:
            cats_v = [k for k, v in vocab_json.items() if isinstance(v, list)]
            cat_sel = st.selectbox("Categoria do Vocabulário:", cats_v, key="voc_cat_sel")
            itens_v = list(vocab_json.get(cat_sel) or [])
            df_voc = pd.DataFrame({"Item": itens_v})
            st.caption("Clique em uma linha para editar ou excluir o termo — depois salve direto em `unidades/<UF>/vocabulario.json`.")
            ev_voc = st.dataframe(df_voc, use_container_width=True, hide_index=True, height=240, on_select="rerun", selection_mode="single-row", key="tbl_voc_edit")

            vc1, vc2 = st.columns(2)
            with vc1:
                if ev_voc and getattr(ev_voc, "selection", None) and ev_voc.selection.rows:
                    v_idx = ev_voc.selection.rows[0]
                    novo_termo = st.text_input("Editar termo selecionado:", value=str(itens_v[v_idx]), key=f"voc_ed_{cat_sel}_{v_idx}")
                    b_s, b_d = st.columns(2)
                    if b_s.button("💾 Atualizar Termo", disabled=not perms["concluir_arquivar"], key="btn_voc_upd"):
                        voc_novo = dict(vocab_json)
                        voc_novo[cat_sel] = list(itens_v)
                        voc_novo[cat_sel][v_idx] = novo_termo.strip()
                        ok_v, msg_v = lib_store.write_text("unidades", "vocabulario.json", json.dumps(voc_novo, ensure_ascii=False, indent=2), usuario_email=email_logado, uf=uf_ativa)
                        if ok_v:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = msg_v
                            st.rerun()
                        else:
                            st.error(msg_v)
                    if b_d.button("🗑️ Remover Termo", disabled=not perms["concluir_arquivar"], key="btn_voc_del"):
                        voc_novo = dict(vocab_json)
                        voc_novo[cat_sel] = [x for i, x in enumerate(itens_v) if i != v_idx]
                        ok_v, msg_v = lib_store.write_text("unidades", "vocabulario.json", json.dumps(voc_novo, ensure_ascii=False, indent=2), usuario_email=email_logado, uf=uf_ativa)
                        if ok_v:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = msg_v
                            st.rerun()
                        else:
                            st.error(msg_v)
            with vc2:
                add_termo = st.text_input("Adicionar novo termo à categoria:", value="", key=f"voc_add_{cat_sel}")
                if st.button("➕ Adicionar Termo", disabled=(not perms["concluir_arquivar"] or not add_termo.strip()), key="btn_voc_add"):
                    voc_novo = dict(vocab_json)
                    voc_novo[cat_sel] = list(itens_v) + [add_termo.strip()]
                    ok_v, msg_v = lib_store.write_text("unidades", "vocabulario.json", json.dumps(voc_novo, ensure_ascii=False, indent=2), usuario_email=email_logado, uf=uf_ativa)
                    if ok_v:
                        _cached_camada_config.clear()
                        st.session_state["_sigeac_toast"] = msg_v
                        st.rerun()
                    else:
                        st.error(msg_v)

    with t_b4:
        if jurs_json:
            st.caption(f"{len(jurs_json)} municípios carregados de `unidades/{uf_ativa}/jurisdicoes.json`.")
            st.dataframe(pd.DataFrame(list(jurs_json.values())), use_container_width=True, hide_index=True)
        else:
            st.info("Nenhum `jurisdicoes.json` carregado para esta UF.")

    with t_b5:
        st.caption("Clique em uma linha da tabela **ONU + GHS** para consultar ou editar os parâmetros de risco.")
        onu_list = list(load_onu_table().values())
        df_onu = pd.DataFrame(onu_list)
        ev_onu = st.dataframe(df_onu, use_container_width=True, hide_index=True, height=280, on_select="rerun", selection_mode="single-row", key="tbl_onu_edit")
        if ev_onu and getattr(ev_onu, "selection", None) and ev_onu.selection.rows and not df_onu.empty:
            o_idx = ev_onu.selection.rows[0]
            o_row = df_onu.iloc[o_idx].to_dict()
            with st.form(f"form_onu_{o_idx}", border=True):
                st.markdown(f"**Editando Produto ONU `{o_row.get('nro_onu','')}`:** {o_row.get('nome_produto','')}")
                oc1, oc2, oc3 = st.columns(3)
                o_nome = oc1.text_input("Nome do Produto:", value=str(o_row.get("nome_produto") or ""))
                o_cls = oc2.text_input("Classe ONU:", value=str(o_row.get("classe_onu") or ""))
                o_ghs = oc3.text_input("Frases GHS:", value=str(o_row.get("frases_ghs") or ""))
                o_9966 = oc1.selectbox("Classe Lei 9.966 (opcional):", ["", "A", "B", "C", "D", "OS"], index=0)
                o_lim = oc2.text_input("Limite / Observação:", value=str(o_row.get("observacao") or ""))
                if st.form_submit_button("💾 Salvar override em blocos_local/ ou baixar CSV", type="primary"):
                    df_onu_upd = df_onu.copy()
                    df_onu_upd.at[o_idx, "nome_produto"] = o_nome
                    df_onu_upd.at[o_idx, "classe_onu"] = o_cls
                    df_onu_upd.at[o_idx, "frases_ghs"] = o_ghs
                    if "observacao" in df_onu_upd.columns:
                        df_onu_upd.at[o_idx, "observacao"] = o_lim
                    if perms["laudo_modular"] and o_nome.strip():
                        ok_op, msg_op = lib_store.save_new_product_block_to_unit(
                            o_nome.strip(),
                            {
                                "nro_onu": str(o_row.get("nro_onu") or ""),
                                "classe_onu": o_cls,
                                "frases_ghs": o_ghs,
                                "classe_9966": o_9966 or "Sem Informação",
                                "oleoso": "Oleoso" if o_9966 == "A" else "Não Oleoso",
                                "parecer_ref": o_lim or "Conforme catálogo ONU/GHS",
                                "tipo_produto": f"<p class='Texto_Justificado'>{o_nome} (ONU {o_row.get('nro_onu','')}, Classe {o_cls}, GHS {o_ghs}).</p>",
                                "interacao_marinha": "<p class='Texto_Justificado'></p>",
                                "dispersao": "<p class='Texto_Justificado'></p>",
                                "dimensao_dano": "<p class='Texto_Justificado'></p>",
                                "sancoes_cabiveis": "",
                                "legislacao_aplicavel": "",
                                "referencias": "",
                            },
                            uf_ativa, unit_cfg, email_logado,
                        )
                        if ok_op:
                            _cached_camada_config.clear()
                            st.session_state["_sigeac_toast"] = msg_op
                            st.rerun()
                    st.download_button("⬇️ Baixar onu_ghs.csv atualizado (p/ GitHub)", data=df_onu_upd.to_csv(index=False).encode("utf-8"), file_name="onu_ghs.csv", mime="text/csv")

    with t_b_adm:
        st.subheader("🛠️ Manutenção da Base, Recálculo ViaPrev & Importação Incremental")
        if not perms["concluir_arquivar"]:
            st.info("🔒 Ferramentas restritas a **Editor Regional** e **Administrador**.")
        else:
            st.markdown("### 1. Recálculo Retroativo de Risco Terrestre (ViaPrev)")
            st.caption(
                "Cruza todos os incidentes terrestres com coordenadas válidas contra as camadas do ViaPrev "
                "(Terras Indígenas, UCs, Hidrografia ANA por UF e Áreas de Risco CPRM) e gera uma prévia **Antes × Depois** antes de gravar."
            )
            if not vp_ativo:
                st.warning("Configure `[viaprev].GITHUB_BASE_URL` nos *Secrets* (ou `VIAPREV_DATA_DIR` local) para habilitar o recálculo retroativo.")
            else:
                if st.button("🔍 Simular Recálculo ViaPrev na Base Terrestre", type="primary", key="btn_sim_vp_lote"):
                    with st.spinner("Carregando camadas ViaPrev (1x) e avaliando todos os incidentes terrestres..."):
                        df_prev_vp, st_vp = recalcular_risco_terrestre_lote(
                            df_incidentes_vivo,
                            uf_padrao=uf_ativa,
                            github_base_url=viaprev_cfg["github_base_url"],
                            github_token=viaprev_cfg["github_token"],
                        )
                    st.session_state["vp_lote_prev"] = df_prev_vp
                    st.session_state["vp_lote_stats"] = st_vp

                st_vp_mem = st.session_state.get("vp_lote_stats")
                df_prev_mem = st.session_state.get("vp_lote_prev")
                if st_vp_mem:
                    if not st_vp_mem.get("ok"):
                        st.error(st_vp_mem.get("erro", "Falha no recálculo."))
                    else:
                        v1, v2, v3, v4 = st.columns(4)
                        v1.metric("Total na Base", st_vp_mem["total_base"])
                        v2.metric("Terrestres c/ Coordenadas", st_vp_mem["elegiveis_terrestres"])
                        v3.metric("Registros c/ Alteração", st_vp_mem["alterados"])
                        v4.metric("Subiram p/ Prioritário", st_vp_mem["subiram_prioritario"])

                        if df_prev_mem is not None and not df_prev_mem.empty:
                            so_mud = st.checkbox("Mostrar apenas registros com alteração", value=True, key="chk_vp_mud")
                            df_vp_show = df_prev_mem[df_prev_mem["mudou"]] if so_mud else df_prev_mem
                            st.dataframe(df_vp_show, use_container_width=True, hide_index=True, height=280)

                            df_to_apply = df_prev_mem[df_prev_mem["mudou"]].copy()
                            if not df_to_apply.empty:
                                anotar_obs = st.checkbox("Anotar resumo `[ViaPrev Geo X: ...]` nas Observações", value=True, key="chk_vp_obs")
                                if st.button(f"☁️ Aplicar {len(df_to_apply)} Alteração(ões) na Base", type="primary", key="btn_apply_vp_lote"):
                                    prog = st.progress(0.0, text="Atualizando registros...")
                                    ok_cnt, err_list = 0, []
                                    df_work = df_incidentes_vivo.copy()
                                    for i_a, (_, r_ch) in enumerate(df_to_apply.iterrows(), start=1):
                                        id_a = str(r_ch["id_incidente"])
                                        hit_a = df_work[df_work["id_incidente"].astype(str) == id_a]
                                        if hit_a.empty:
                                            continue
                                        rec_a = hit_a.iloc[0].to_dict()
                                        rec_a["score_risco"] = float(r_ch["score_depois"])
                                        rec_a["nivel_risco"] = str(r_ch["nivel_depois"])
                                        rec_a["prioridade"] = str(r_ch["prioridade_depois"])
                                        if anotar_obs:
                                            tag_vp = f"[ViaPrev Geo {r_ch['geo_nivel_viaprev']}: {r_ch['resumo_viaprev']}]"
                                            obs_cur = str(rec_a.get("observacoes") or "").strip()
                                            obs_cur = re.sub(r"\[ViaPrev Geo \d:[^\]]*\]", "", obs_cur).strip()
                                            rec_a["observacoes"] = f"{obs_cur} {tag_vp}".strip() if obs_cur else tag_vp
                                        if usar_sp_inc:
                                            pay_a = build_power_automate_payload(
                                                rec_a, {"fluxo_id": rec_a.get("fluxo_id", ""), "prazo_dias": int(rec_a.get("prazo_relatorio_dias") or 30), "alertar_chefe": False},
                                                acao="Upsert",
                                            )
                                            ok_i, msg_i = upsert_incidente_sp(creds["url_incidentes"], creds["webhook_key"], pay_a)
                                            if ok_i:
                                                df_work = aplicar_delta_local_df(df_work, id_a, rec_a)
                                                ok_cnt += 1
                                            else:
                                                err_list.append(f"{id_a}: {msg_i}")
                                            time.sleep(0.2)
                                        else:
                                            upsert_incidente(rec_a, DEFAULT_DB_PATH, prefixo_id=prefixo_id)
                                            ok_cnt += 1
                                        prog.progress(i_a / len(df_to_apply), text=f"Atualizando {i_a}/{len(df_to_apply)}: {id_a}")
                                    if usar_sp_inc:
                                        st.session_state["df_incidentes_sp"] = df_work
                                    st.session_state.pop("vp_lote_prev", None)
                                    st.session_state.pop("vp_lote_stats", None)
                                    if err_list:
                                        st.warning(f"{ok_cnt} atualizado(s), {len(err_list)} falha(s): " + "; ".join(err_list[:5]))
                                    else:
                                        st.session_state["_sigeac_toast"] = f"{ok_cnt} incidente(s) terrestre(s) recalculado(s) com ViaPrev!"
                                        st.rerun()

            st.divider()
            st.markdown("### 2. Importação Incremental de Novos Acidentes (Data de Corte)")
            st.caption(
                "Envie a planilha atualizada (`.xlsx` — tanto no formato original *Investigação do Acidente* quanto no padrão *SIGEAC_Incidentes*). "
                "O sistema filtra automaticamente o que já existe por **SIEMA / Processo SEI / ID** e importa **apenas os registros novos**."
            )
            up_inc = st.file_uploader("Selecionar planilha atualizada (.xlsx):", type=["xlsx"], key="up_inc_excel")
            if up_inc is not None:
                novos_recs, st_imp = extrair_novos_registros_excel(
                    up_inc.read(),
                    df_incidentes_vivo,
                    uf_sigla=uf_ativa,
                    prefixo_id=prefixo_id,
                    processos_consolidados=set(unit_cfg.get("processos_consolidados_ids") or []),
                )
                if not st_imp.get("ok"):
                    st.error(st_imp.get("erro", "Erro ao ler planilha."))
                else:
                    ic1, ic2, ic3 = st.columns(3)
                    ic1.metric("Linhas na Planilha", st_imp["total_planilha"])
                    ic2.metric("Já Existentes (Ignorados)", st_imp["ja_existentes"])
                    ic3.metric("Novos p/ Importar", st_imp["novos"])
                    st.caption(f"Formato detectado: **{st_imp['formato']}**")
                    if not novos_recs:
                        st.success("Base já está 100% em dia com esta planilha — nenhum registro novo encontrado.")
                    else:
                        df_nov = pd.DataFrame(novos_recs)
                        cols_nov = [c for c in ["id_incidente", "processo_tramitacao_sei", "nro_siema", "data_incidente", "origem", "empresa", "produto_harmonizado", "municipio", "estado_investigacao"] if c in df_nov.columns]
                        st.dataframe(df_nov[cols_nov], use_container_width=True, hide_index=True, height=260)
                        if st.button(f"📥 Importar Apenas os {len(novos_recs)} Novo(s) Registro(s)", type="primary", key="btn_exec_inc_imp"):
                            prog_i = st.progress(0.0, text="Importando novos registros...")
                            ok_n, errs_n = 0, []
                            df_work_i = df_incidentes_vivo.copy()
                            for k_i, rec_n in enumerate(novos_recs, start=1):
                                if usar_sp_inc:
                                    pay_n = build_power_automate_payload(
                                        rec_n, {"fluxo_id": rec_n.get("fluxo_id", ""), "prazo_dias": int(rec_n.get("prazo_relatorio_dias") or 30), "alertar_chefe": False},
                                        prefixo_id=prefixo_id, acao="Upsert",
                                    )
                                    ok_r, msg_r = upsert_incidente_sp(creds["url_incidentes"], creds["webhook_key"], pay_n)
                                    if ok_r:
                                        df_work_i = aplicar_delta_local_df(df_work_i, rec_n["id_incidente"], rec_n)
                                        ok_n += 1
                                    else:
                                        errs_n.append(f"{rec_n['id_incidente']}: {msg_r}")
                                    time.sleep(0.2)
                                else:
                                    upsert_incidente(rec_n, DEFAULT_DB_PATH, prefixo_id=prefixo_id)
                                    ok_n += 1
                                prog_i.progress(k_i / len(novos_recs), text=f"Importando {k_i}/{len(novos_recs)}: {rec_n['id_incidente']}")
                            if usar_sp_inc:
                                st.session_state["df_incidentes_sp"] = df_work_i
                            if errs_n:
                                st.warning(f"{ok_n} importado(s), {len(errs_n)} falha(s): " + "; ".join(errs_n[:5]))
                            else:
                                st.session_state["_sigeac_toast"] = f"{ok_n} novo(s) incidente(s) importado(s) com sucesso!"
                                st.rerun()
