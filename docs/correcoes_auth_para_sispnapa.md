# Checklist de Segurança para portar de volta ao `sispnapa_v1_21_3.py`

Ao extrair o login do SisPNAPA para `core/auth.py` no SIGEAC Tramitação, foram corrigidos 8 pontos que também valem ser aplicados no SisPNAPA:
1. Remover definição duplicada de `gerar_e_enviar_otp` (`L33154` vs `L38770`) e leitura duplicada de `URL_FLOW_OTP`.
2. Remover `SENHA_PADRAO = "pnapa123"` hardcoded e texto na tela de login (`L38765`, `L38822`).
3. Trocar SHA-256 sem *salt* (`L33133`) por **PBKDF2-HMAC-SHA256** (`200.000` iterações) com upgrade silencioso no login, removendo fallback em texto puro (`L33152`).
4. Trocar `random.randint` por `secrets.randbelow` no OTP, comparar via `hmac.compare_digest` e bloquear após **5 tentativas**.
5. Elevar senha mínima de `4` para `8` caracteres (`L38953`, `L39234`).
6. Incluir `UF_Residencia` e `Municipio_Residencia` no payload de atualização de senha (`L38963`, `L39279`) para evitar sobrescrever esses campos com vazio.
7. Verificar HTTP `[200, 202]` ao gravar novo `Token` (sem exibir *"Senha alterada com sucesso!"* quando a API falha).
8. Mover `EMAIL_ADMIN` (`L38764`) para `st.secrets["auth"]["ADMINS"]`.
