"""
Autenticação compartilhada SIGEAC / SisPNAPA com correções de segurança:
- Reutiliza as mesmas listas SharePoint 'Equipes' e 'Unidades' e o mesmo 'URL_FLOW_OTP'.
- Mantém compatibilidade com o header X-SisPNAPA-Key e hashes SHA-256 legados (upgrade p/ PBKDF2 no login).
- Remove senha padrão hardcoded e fallback em texto puro.
- OTP com CSPRNG (secrets), hash em memória, TTL de 10 min e bloqueio após 5 tentativas.
- Senha mínima de 8 caracteres.
- Preserva UF_Residencia e Municipio_Residencia ao gravar novo hash no Power Automate.
- Verifica HTTP [200, 202] antes de confirmar gravação ou autenticar.
- Suporta os 4 perfis do SIGEAC Tramitação: Administrador, Editor Regional, Apoio / Terceirizado, Visualização.
"""

import hashlib
import hmac
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import pandas as pd
from core.config import LISTA_UFS, PERFIS_SIGEAC
from core.http_client import post_power_automate_resiliente

PBKDF2_ALGO = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 200_000
MIN_SENHA_CHARS = 8
OTP_TTL_SEGUNDOS = 600
MAX_OTP_TENTATIVAS = 5


# ------------------------------------------------------------------
# Criptografia de Senha (PBKDF2 + upgrade transparente de SHA-256 legado)
# ------------------------------------------------------------------
def hash_senha_pbkdf2(senha: str) -> str:
    if not senha:
        return ""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS)
    return f"{PBKDF2_ALGO}${PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def _hash_sha256_legado(senha: str) -> str:
    return hashlib.sha256(senha.encode("utf-8")).hexdigest()


def is_token_vazio(token_armazenado: Any) -> bool:
    s = str(token_armazenado or "").strip()
    return (not s) or s.lower() in {"nan", "none", "null"}


def validar_senha(senha_digitada: str, token_armazenado: Any) -> Tuple[bool, bool]:
    """
    Valida a senha digitada contra:
      1) Hash PBKDF2-HMAC-SHA256 atual ('pbkdf2_sha256$iters$salt$hex')
      2) Hash SHA-256 legado do SisPNAPA (64 chars hex) -> solicita upgrade silencioso
    Retorna (ok, precisa_upgrade_pbkdf2). Nunca aceita texto puro nem senha padrão hardcoded.
    """
    if not senha_digitada or is_token_vazio(token_armazenado):
        return False, False

    token_limpo = str(token_armazenado).strip()

    # 1. Formato atual PBKDF2
    if token_limpo.startswith(f"{PBKDF2_ALGO}$"):
        partes = token_limpo.split("$")
        if len(partes) != 4:
            return False, False
        try:
            iters = int(partes[1])
            salt, expected_hex = partes[2], partes[3]
        except ValueError:
            return False, False
        dk = hashlib.pbkdf2_hmac("sha256", senha_digitada.encode("utf-8"), salt.encode("utf-8"), iters)
        return hmac.compare_digest(dk.hex(), expected_hex), False

    # 2. Retrocompatibilidade com SHA-256 legado (SisPNAPA)
    if len(token_limpo) == 64 and all(c in "0123456789abcdefABCDEF" for c in token_limpo):
        calc = _hash_sha256_legado(senha_digitada).lower()
        ok = hmac.compare_digest(calc, token_limpo.lower())
        return ok, ok  # se válido, faz upgrade automático para PBKDF2

    # Sem fallback em texto puro
    return False, False


def validar_politica_senha(senha: str, confirmacao: str) -> Tuple[bool, str]:
    if not senha or len(senha) < MIN_SENHA_CHARS:
        return False, f"A senha deve ter pelo menos {MIN_SENHA_CHARS} caracteres."
    if senha != confirmacao:
        return False, "As senhas digitadas não coincidem."
    return True, ""


# ------------------------------------------------------------------
# OTP Seguro (CSPRNG + hash em memória + TTL + limite de 5 tentativas)
# ------------------------------------------------------------------
def gerar_codigo_otp() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


def hash_otp(codigo: str) -> str:
    return hashlib.sha256(str(codigo or "").strip().encode("utf-8")).hexdigest()


def gerar_e_enviar_otp(
    email_destinatario: str,
    nome_destinatario: str,
    url_flow_otp: str,
    webhook_secret_key: str,
    session_state: Dict[str, Any],
) -> Tuple[bool, str]:
    """Gera OTP de 6 dígitos (CSPRNG), armazena apenas seu hash no session_state e envia via Power Automate."""
    if not url_flow_otp or not str(url_flow_otp).strip():
        return False, "URL_FLOW_OTP não configurada nos segredos (st.secrets)."
    if not webhook_secret_key or not str(webhook_secret_key).strip():
        return False, "WEBHOOK_SECRET_KEY não configurada nos segredos (st.secrets)."

    codigo = gerar_codigo_otp()
    payload = {
        "destinatario": str(email_destinatario).strip().lower(),
        "codigo": codigo,
        "nome": str(nome_destinatario).strip(),
    }
    try:
        resp = post_power_automate_resiliente(
            url_flow_otp,
            payload,
            webhook_secret_key=webhook_secret_key,
            timeout=20,
            max_tentativas=2,
            permitir_retry_timeout=False,
        )
        if resp.status_code in (200, 202):
            session_state["otp_hash"] = hash_otp(codigo)
            session_state["otp_timestamp"] = time.time()
            session_state["otp_tentativas"] = 0
            return True, "Código enviado para seu e-mail institucional."
        return False, f"O Power Automate recusou o envio (HTTP {resp.status_code})."
    except Exception as exc:
        return False, f"Falha de conexão ao enviar código: {exc}"


def verificar_otp(codigo_digitado: str, session_state: Dict[str, Any]) -> Tuple[bool, str]:
    """Valida OTP com tempo constante, expiração (10 min) e bloqueio após 5 tentativas erradas."""
    otp_hash_esperado = session_state.get("otp_hash", "")
    ts = float(session_state.get("otp_timestamp", 0) or 0)
    tentativas = int(session_state.get("otp_tentativas", 0) or 0)

    if not otp_hash_esperado:
        return False, "Nenhum código ativo. Solicite um novo código."
    if tentativas >= MAX_OTP_TENTATIVAS:
        return False, "Limite de 5 tentativas excedido. Cancele e solicite um novo código."
    if (time.time() - ts) > OTP_TTL_SEGUNDOS:
        return False, "O código expirou (limite de 10 minutos). Solicite um novo."

    cod_limpo = str(codigo_digitado or "").strip()
    if hmac.compare_digest(hash_otp(cod_limpo), otp_hash_esperado):
        return True, "Código validado."

    tentativas += 1
    session_state["otp_tentativas"] = tentativas
    restantes = max(0, MAX_OTP_TENTATIVAS - tentativas)
    if restantes == 0:
        session_state.pop("otp_hash", None)
        return False, "Código incorreto. Limite de tentativas atingido; solicite um novo código."
    return False, f"Código incorreto. Tentativas restantes: {restantes}."


# ------------------------------------------------------------------
# Persistência Segura do Token na Lista 'Equipes' do SisPNAPA
# ------------------------------------------------------------------
def _str_limpo(val: Any, default: str = "") -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return default
    s = str(val).strip()
    return default if s.lower() in {"nan", "none", "null"} else s


def montar_payload_atualizar_token(dados_usuario: Dict[str, Any], email_usuario: str, novo_hash: str) -> Dict[str, Any]:
    """
    Monta payload 'Editar' para URL_FLOW_EQUIPES preservando TODOS os campos do servidor,
    corrigindo o bug do SisPNAPA que omitia UF_Residencia e Municipio_Residencia.
    """
    raw_ded = pd.to_numeric(dados_usuario.get("Dedicacao_Maxima"), errors="coerce")
    dedic = int(round(float(raw_ded))) if (pd.notna(raw_ded) and float(raw_ded) > 0) else 30

    return {
        "Acao": "Editar",
        "ID_SERV": int(float(dados_usuario.get("ID_SERV", 0) or 0)),
        "Servidor": _str_limpo(dados_usuario.get("Servidor")),
        "UF_Servidor": _str_limpo(dados_usuario.get("UF_Servidor"), "DF").upper(),
        "Lotacao": _str_limpo(dados_usuario.get("Lotacao")),
        "UF_Residencia": _str_limpo(dados_usuario.get("UF_Residencia")).upper(),
        "Municipio_Residencia": _str_limpo(dados_usuario.get("Municipio_Residencia")),
        "Funcao": _str_limpo(dados_usuario.get("Funcao")),
        "Dedicacao_Maxima": dedic,
        "Equipe_Emergencias": _str_limpo(dados_usuario.get("Equipe_Emergencias"), "Não"),
        "Fiscal": _str_limpo(dados_usuario.get("Fiscal"), "Não"),
        "AEAC": _str_limpo(dados_usuario.get("AEAC"), "Não"),
        "E_mail": str(email_usuario).strip().lower(),
        "Perfil": _str_limpo(dados_usuario.get("Perfil"), "Visualização"),
        "Token": novo_hash,
    }


def salvar_token_sharepoint(
    url_flow_equipes: str,
    webhook_secret_key: str,
    dados_usuario: Dict[str, Any],
    email_usuario: str,
    novo_hash: str,
) -> Tuple[bool, str]:
    """Grava o novo hash PBKDF2 na lista 'Equipes' e verifica HTTP 200/202 (sem falso positivo)."""
    if not url_flow_equipes or not webhook_secret_key:
        return False, "Credenciais de URL_FLOW_EQUIPES ou WEBHOOK_SECRET_KEY ausentes."
    payload = montar_payload_atualizar_token(dados_usuario, email_usuario, novo_hash)
    if payload["ID_SERV"] <= 0:
        return False, "ID_SERV inválido para atualização de credencial."
    try:
        resp = post_power_automate_resiliente(
            url_flow_equipes,
            payload,
            webhook_secret_key=webhook_secret_key,
            timeout=30,
            max_tentativas=2,
            permitir_retry_timeout=False,
        )
        if resp.status_code in (200, 202):
            return True, "Senha atualizada com segurança no SharePoint."
        return False, f"O Power Automate recusou a gravação (HTTP {resp.status_code})."
    except Exception as exc:
        return False, f"Erro de conexão ao gravar senha: {exc}"


# ------------------------------------------------------------------
# Resolução de Perfis (4 papéis do SIGEAC) & Permissões (RBAC)
# ------------------------------------------------------------------
def resolver_perfil_sigeac(
    dados_usuario: Dict[str, Any],
    email_usuario: str,
    admins: List[str],
    overrides_por_email: Optional[Dict[str, str]] = None,
) -> str:
    email_n = str(email_usuario or "").strip().lower()
    admins_norm = {str(a).strip().lower() for a in (admins or []) if str(a).strip()}
    if email_n in admins_norm:
        return "Administrador"

    if overrides_por_email:
        for k, v in overrides_por_email.items():
            if str(k).strip().lower() == email_n and str(v).strip() in PERFIS_SIGEAC:
                return str(v).strip()

    perfil_raw = _str_limpo(dados_usuario.get("Perfil"), "Visualização")
    p_low = perfil_raw.lower()
    if "admin" in p_low:
        return "Administrador"
    if "apoio" in p_low or "terceir" in p_low or "auxiliar" in p_low:
        return "Apoio / Terceirizado"
    if "editor" in p_low or "analista" in p_low or "regional" in p_low:
        return "Editor Regional"
    return "Visualização"


def permissoes_do_perfil(perfil: str) -> Dict[str, bool]:
    """Matriz única de permissões (RBAC) do SIGEAC Tramitação."""
    p = str(perfil or "Visualização").strip()
    eh_admin = p == "Administrador"
    eh_editor = p in ("Administrador", "Editor Regional")
    eh_apoio_ou_mais = p in ("Administrador", "Editor Regional", "Apoio / Terceirizado")
    return {
        "visualizar": True,
        "criar_triagem": eh_apoio_ou_mais,
        "editar_andamento_inicial": eh_apoio_ou_mais,  # 1ª diligência, chegada de relatório, prorrogação
        "gerar_minutas_diligencia": eh_apoio_ou_mais,
        "concluir_arquivar": eh_editor,  # IT conclusiva, Relatório de Vistoria final, arquivamento
        "laudo_modular": eh_editor,
        "excluir_registro": eh_admin,
        "administrar_config": eh_admin,
    }


def autenticar_sessao(
    session_state: Dict[str, Any],
    dados_usuario: Dict[str, Any],
    email_usuario: str,
    perfil_resolvido: str,
) -> None:
    session_state["autenticado"] = True
    session_state["email_logado"] = str(email_usuario).strip().lower()
    session_state["perfil_usuario"] = perfil_resolvido
    session_state["uf_usuario"] = _str_limpo(dados_usuario.get("UF_Servidor"), "SP").upper()
    if session_state["uf_usuario"] not in LISTA_UFS:
        session_state["uf_usuario"] = "SP"
    session_state["nome_usuario"] = _str_limpo(dados_usuario.get("Servidor"), "Servidor")
    session_state["lotacao_usuario"] = _str_limpo(dados_usuario.get("Lotacao"), "")
    session_state["id_serv_logado"] = int(float(dados_usuario.get("ID_SERV", 0) or 0))


def encerrar_sessao(session_state: Dict[str, Any]) -> None:
    chaves = [
        "autenticado", "email_logado", "perfil_usuario", "uf_usuario",
        "nome_usuario", "lotacao_usuario", "id_serv_logado", "etapa_login",
        "motivo_otp", "otp_hash", "otp_timestamp", "otp_tentativas",
        "temp_usuario_dados", "temp_email", "etapa_troca_senha",
        "temp_nova_senha_troca", "parsed_sei", "current_inc",
    ]
    for k in chaves:
        session_state.pop(k, None)
    session_state["autenticado"] = False
    session_state["etapa_login"] = "credenciais"


def carregar_credenciais_secrets(secrets_obj: Any) -> Dict[str, Any]:
    """Lê st.secrets de forma segura sem valores de senha padrão no código."""
    pa = secrets_obj.get("power_automate", {}) if hasattr(secrets_obj, "get") else {}
    auth_cfg = secrets_obj.get("auth", {}) if hasattr(secrets_obj, "get") else {}
    admins = list(auth_cfg.get("ADMINS", []) or [])
    overrides = dict(auth_cfg.get("PERFIS_SIGEAC", {}) or {})
    return {
        "url_equipes": str(pa.get("URL_FLOW_EQUIPES", "") or "").strip(),
        "url_unidades": str(pa.get("URL_FLOW_UNIDADES", "") or "").strip(),
        "url_otp": str(pa.get("URL_FLOW_OTP", "") or "").strip(),
        "url_incidentes": str(pa.get("URL_FLOW_INCIDENTES", "") or "").strip(),
        "webhook_key": str(pa.get("WEBHOOK_SECRET_KEY", "") or "").strip(),
        "admins": [str(a).strip().lower() for a in admins if str(a).strip()],
        "overrides_perfis": overrides,
    }


def renderizar_gate_login_streamlit(
    df_servidores: pd.DataFrame,
    creds: Dict[str, Any],
    app_title: str,
    app_subtitle: str,
    app_version: str,
    on_clear_cache: Optional[Callable[[], None]] = None,
) -> bool:
    """
    Exibe a tela de login corporativa (@ibama.gov.br) com:
    - Login por e-mail + senha (PBKDF2 / SHA-256 legado com upgrade silencioso)
    - 1º acesso sem senha padrão hardcoded (OTP direto para o e-mail cadastrado)
    - Esqueci minha senha com OTP de 6 dígitos (TTL 10 min, máx 5 tentativas)
    Retorna True se autenticado; caso contrário chama st.stop().
    """
    import streamlit as st

    if "autenticado" not in st.session_state:
        st.session_state["autenticado"] = False
        st.session_state["etapa_login"] = "credenciais"

    if st.session_state.get("autenticado"):
        return True

    st.markdown(
        f"<h1 style='text-align: center; color: #0F172A; margin-top: 5vh; margin-bottom: 4px;'>🔐 {app_title}</h1>",
        unsafe_allow_html=True,
    )
    st.markdown(
        f"<p style='text-align: center; color: #475569; margin-bottom: 18px;'>{app_subtitle} &nbsp;·&nbsp; "
        f"<span style='background-color:#E6F2EA; color:#1E4620; border:1px solid #B7D7C0; border-radius:999px; "
        f"padding:2px 10px; font-size:0.82em; font-weight:700;'>{app_version}</span></p>",
        unsafe_allow_html=True,
    )

    if not creds.get("url_equipes") or not creds.get("webhook_key"):
        st.error(
            "⚠️ Configuração de autenticação incompleta (`st.secrets`). "
            "Configure `URL_FLOW_EQUIPES`, `URL_FLOW_OTP` e `WEBHOOK_SECRET_KEY` em `.streamlit/secrets.toml` "
            "(veja `.streamlit/secrets.toml.example`). Para teste offline em desktop Windows/Mac, "
            "defina a variável de ambiente `SIGEAC_LOCAL_MODE=1`."
        )
        st.stop()

    _, col_box, _ = st.columns([1, 1.5, 1])
    with col_box:
        etapa = st.session_state.get("etapa_login", "credenciais")

        if etapa == "credenciais":
            with st.form("sigeac_form_login", border=True):
                st.markdown("#### Acesso Corporativo (Cadastro Unificado SisPNAPA)")
                email_in = st.text_input("E-mail Institucional (@ibama.gov.br):").strip().lower()
                senha_in = st.text_input("Senha:", type="password").strip()
                st.caption("💡 Primeiro acesso ou sem senha cadastrada? Clique abaixo em **Ativar 1º Acesso / Redefinir Senha**.")
                entrar = st.form_submit_button("Entrar no Sistema", type="primary", use_container_width=True)

                if entrar:
                    if not email_in or not senha_in:
                        st.warning("Preencha e-mail e senha.")
                    elif df_servidores.empty or "E_mail" not in df_servidores.columns:
                        st.error("Base de servidores indisponível no momento. Tente atualizar em instantes.")
                    else:
                        match = df_servidores[
                            df_servidores["E_mail"].astype(str).str.strip().str.lower() == email_in
                        ]
                        if match.empty:
                            st.error("E-mail não encontrado na lista de Equipes. Solicite cadastro ao Administrador.")
                        else:
                            d_user = match.iloc[0].to_dict()
                            token_db = d_user.get("Token", "")
                            if is_token_vazio(token_db):
                                st.info("Conta ainda sem senha definida. Use **Ativar 1º Acesso / Redefinir Senha** abaixo para receber seu código OTP por e-mail.")
                            else:
                                ok, precisa_upgrade = validar_senha(senha_in, token_db)
                                if not ok:
                                    st.error("Senha incorreta.")
                                else:
                                    if precisa_upgrade:
                                        ok_up, _ = salvar_token_sharepoint(
                                            creds["url_equipes"], creds["webhook_key"],
                                            d_user, email_in, hash_senha_pbkdf2(senha_in),
                                        )
                                        if ok_up and on_clear_cache:
                                            on_clear_cache()
                                    perfil_res = resolver_perfil_sigeac(
                                        d_user, email_in, creds["admins"], creds["overrides_perfis"]
                                    )
                                    autenticar_sessao(st.session_state, d_user, email_in, perfil_res)
                                    st.rerun()

            if st.button("🔑 Ativar 1º Acesso / Esqueci Minha Senha", use_container_width=True, key="sigeac_btn_otp_req"):
                st.session_state["etapa_login"] = "solicitar_otp"
                st.rerun()

        elif etapa == "solicitar_otp":
            with st.form("sigeac_form_solicitar_otp", border=True):
                st.markdown("#### 🔑 Validação por E-mail Institucional")
                st.caption("Enviaremos um código numérico de 6 dígitos para o seu e-mail cadastrado em `Equipes`.")
                email_rec = st.text_input("E-mail Institucional (@ibama.gov.br):").strip().lower()
                c1, c2 = st.columns(2)
                enviar_otp = c1.form_submit_button("📨 Enviar Código", type="primary", use_container_width=True)
                voltar = c2.form_submit_button("⬅️ Voltar", use_container_width=True)

                if voltar:
                    st.session_state["etapa_login"] = "credenciais"
                    st.rerun()
                if enviar_otp:
                    if not email_rec or "@" not in email_rec:
                        st.warning("Informe um e-mail institucional válido.")
                    else:
                        match = df_servidores[
                            df_servidores["E_mail"].astype(str).str.strip().str.lower() == email_rec
                        ] if (not df_servidores.empty and "E_mail" in df_servidores.columns) else pd.DataFrame()
                        if match.empty:
                            st.error("E-mail não localizado na base de Equipes.")
                        else:
                            d_user = match.iloc[0].to_dict()
                            with st.spinner("Enviando código de verificação..."):
                                ok_env, msg_env = gerar_e_enviar_otp(
                                    email_rec, str(d_user.get("Servidor", "Servidor")),
                                    creds["url_otp"], creds["webhook_key"], st.session_state,
                                )
                            if ok_env:
                                st.session_state["temp_usuario_dados"] = d_user
                                st.session_state["temp_email"] = email_rec
                                st.session_state["etapa_login"] = "verificar_otp"
                                st.rerun()
                            else:
                                st.error(msg_env)

        elif etapa == "verificar_otp":
            with st.form("sigeac_form_validar_otp", border=True):
                email_dest = st.session_state.get("temp_email", "")
                st.markdown("#### 🔐 Definir Senha Segura")
                st.info(f"Código de 6 dígitos enviado para **{email_dest}** (válido por 10 min · máx. {MAX_OTP_TENTATIVAS} tentativas).")
                cod_dig = st.text_input("Código de Verificação:", max_chars=6).strip()
                nova_s = st.text_input(f"Nova Senha (mín. {MIN_SENHA_CHARS} caracteres):", type="password").strip()
                conf_s = st.text_input("Confirme a Nova Senha:", type="password").strip()
                c1, c2 = st.columns(2)
                confirmar = c1.form_submit_button("✅ Salvar e Entrar", type="primary", use_container_width=True)
                cancelar = c2.form_submit_button("⬅️ Cancelar", use_container_width=True)

                if cancelar:
                    for k in ("otp_hash", "otp_timestamp", "otp_tentativas", "temp_usuario_dados", "temp_email"):
                        st.session_state.pop(k, None)
                    st.session_state["etapa_login"] = "credenciais"
                    st.rerun()

                if confirmar:
                    ok_pol, msg_pol = validar_politica_senha(nova_s, conf_s)
                    if not ok_pol:
                        st.error(msg_pol)
                    else:
                        ok_otp, msg_otp = verificar_otp(cod_dig, st.session_state)
                        if not ok_otp:
                            st.error(msg_otp)
                        else:
                            d_user = st.session_state["temp_usuario_dados"]
                            novo_hash = hash_senha_pbkdf2(nova_s)
                            with st.spinner("Gravando senha criptografada (PBKDF2) no SharePoint..."):
                                ok_sp, msg_sp = salvar_token_sharepoint(
                                    creds["url_equipes"], creds["webhook_key"],
                                    d_user, email_dest, novo_hash,
                                )
                            if not ok_sp:
                                st.error(f"Não foi possível gravar a senha: {msg_sp}")
                            else:
                                if on_clear_cache:
                                    on_clear_cache()
                                for k in ("otp_hash", "otp_timestamp", "otp_tentativas", "temp_usuario_dados", "temp_email"):
                                    st.session_state.pop(k, None)
                                perfil_res = resolver_perfil_sigeac(
                                    d_user, email_dest, creds["admins"], creds["overrides_perfis"]
                                )
                                autenticar_sessao(st.session_state, d_user, email_dest, perfil_res)
                                st.session_state["etapa_login"] = "credenciais"
                                st.rerun()

        st.markdown(
            f"<div style='text-align:center; margin-top:20px; color:#64748B; font-size:0.80rem;'>"
            f"<strong>{app_title} {app_version}</strong> · Autenticação integrada ao tenant M365</div>",
            unsafe_allow_html=True,
        )

    st.stop()
    return False
