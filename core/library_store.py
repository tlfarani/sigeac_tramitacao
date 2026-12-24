"""
Gerenciador das 3 Camadas do SIGEAC Tramitação (v1.2):
  - Camada 1 (Núcleo Comum): código no GitHub
  - Camada 2 (Biblioteca Nacional opt-in): /SIGEAC/biblioteca_nacional/
  - Camada 3 (Pacote da Unidade <UF>): /SIGEAC/unidades/<UF>/

Prioridade de fonte de dados:
  1) SharePoint via URL_FLOW_ARQUIVOS (quando configurado e fora do SIGEAC_LOCAL_MODE)
  2) Diretório local (SIGEAC_DATA_DIR, ./local_sigeac/, ../subir_no_sharepoint/SIGEAC/, ./subir_no_sharepoint/SIGEAC/)
  3) Fallback gracioso vazio (Modo Livre) — o app nunca quebra por falta de arquivos.
"""

import json
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
from core.sharepoint_store import (
    ler_arquivo_sharepoint,
    salvar_arquivo_sharepoint,
    validar_caminho_allowlist,
)

BASE_DIR = os.path.dirname(os.path.dirname(__file__))


def _slugify(nome: str) -> str:
    s = unicodedata.normalize("NFKD", str(nome or "")).encode("ASCII", "ignore").decode("ASCII")
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s.lower()).strip("_")
    return s or "item"


def find_local_sigeac_root() -> Optional[str]:
    """Localiza a pasta local SIGEAC/ quando rodando offline ou em desenvolvimento."""
    candidatos = [
        os.environ.get("SIGEAC_DATA_DIR", "").strip(),
        os.path.join(BASE_DIR, "local_sigeac"),
        os.path.join(BASE_DIR, "subir_no_sharepoint", "SIGEAC"),
        os.path.join(os.path.dirname(BASE_DIR), "subir_no_sharepoint", "SIGEAC"),
    ]
    for c in candidatos:
        if c and os.path.isdir(c):
            return c
    return None


class SigeacLibraryStore:
    """Resolve leitura/escrita nas camadas biblioteca_nacional/ e unidades/<UF>/."""

    def __init__(
        self,
        url_flow_arquivos: str = "",
        webhook_key: str = "",
        local_root: Optional[str] = None,
        usar_sharepoint: bool = True,
    ):
        self.url_flow_arquivos = str(url_flow_arquivos or "").strip()
        self.webhook_key = str(webhook_key or "").strip()
        self.usar_sharepoint = bool(usar_sharepoint and self.url_flow_arquivos and self.webhook_key)
        self.local_root = local_root if local_root is not None else find_local_sigeac_root()

    @property
    def modo_fonte(self) -> str:
        if self.usar_sharepoint:
            return "SharePoint (URL_FLOW_ARQUIVOS)"
        if self.local_root:
            return f"Local ({self.local_root})"
        return "Sem biblioteca conectada (Modo Livre)"

    def _local_path(self, escopo: str, subcaminho: str, uf: str = "") -> Optional[str]:
        if not self.local_root:
            return None
        ok, _ = validar_caminho_allowlist(escopo, uf, subcaminho)
        if not ok:
            return None
        if escopo == "biblioteca_nacional":
            return os.path.join(self.local_root, "biblioteca_nacional", *subcaminho.split("/"))
        return os.path.join(self.local_root, "unidades", str(uf).upper(), *subcaminho.split("/"))

    def read_text(self, escopo: str, subcaminho: str, uf: str = "") -> Tuple[Optional[str], bool]:
        ok, _ = validar_caminho_allowlist(escopo, uf, subcaminho)
        if not ok:
            return None, False

        if self.usar_sharepoint:
            txt, found, _ = ler_arquivo_sharepoint(
                self.url_flow_arquivos, self.webhook_key, escopo, subcaminho, uf=uf
            )
            if found and txt is not None:
                return txt, True

        lp = self._local_path(escopo, subcaminho, uf)
        if lp and os.path.isfile(lp):
            with open(lp, "r", encoding="utf-8") as f:
                return f.read(), True
        return None, False

    def read_json(self, escopo: str, subcaminho: str, uf: str = "") -> Tuple[Optional[Any], bool]:
        txt, ok = self.read_text(escopo, subcaminho, uf=uf)
        if not ok or not txt:
            return None, False
        try:
            return json.loads(txt), True
        except Exception:
            return None, False

    def write_text(
        self,
        escopo: str,
        subcaminho: str,
        conteudo: str,
        usuario_email: str = "",
        uf: str = "",
        permitir_biblioteca_nacional: bool = False,
    ) -> Tuple[bool, str]:
        ok, msg = validar_caminho_allowlist(escopo, uf, subcaminho)
        if not ok:
            return False, msg
        if escopo == "biblioteca_nacional" and not permitir_biblioteca_nacional:
            return False, "Escrita na Biblioteca Nacional restrita a Administradores/Curadores."

        if self.usar_sharepoint:
            return salvar_arquivo_sharepoint(
                self.url_flow_arquivos, self.webhook_key, escopo, subcaminho,
                conteudo, usuario_email, uf=uf,
                permitir_biblioteca_nacional=permitir_biblioteca_nacional,
            )

        lp = self._local_path(escopo, subcaminho, uf)
        if not lp:
            return False, "Nenhuma pasta local SIGEAC configurada nem URL_FLOW_ARQUIVOS ativa."
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        with open(lp, "w", encoding="utf-8") as f:
            f.write(conteudo)
        return True, f"Arquivo salvo localmente em {lp}."

    def list_local_ufs(self) -> List[str]:
        if not self.local_root:
            return []
        un_dir = os.path.join(self.local_root, "unidades")
        if not os.path.isdir(un_dir):
            return []
        return sorted([
            d.upper() for d in os.listdir(un_dir)
            if os.path.isdir(os.path.join(un_dir, d)) and len(d) == 2 and d.isalpha()
        ])

    # ---- Carregadores de alto nível ----
    def load_catalogo_nacional(self) -> Dict[str, Any]:
        data, ok = self.read_json("biblioteca_nacional", "catalogo_biblioteca.json")
        if ok and isinstance(data, dict):
            return data
        return {
            "blocos_produto": [],
            "blocos_bacia": [],
            "templates_email": [],
            "templates_sei": [],
        }

    def load_licencas_federais(self) -> List[Dict[str, Any]]:
        data, ok = self.read_json("biblioteca_nacional", "licencas_federais.json")
        return data if (ok and isinstance(data, list)) else []

    def load_unit_config_json(self, uf: str) -> Dict[str, Any]:
        data, ok = self.read_json("unidades", "config.json", uf=uf)
        return data if (ok and isinstance(data, dict)) else {}

    def load_unit_fluxos(self, uf: str) -> Dict[str, Any]:
        data, ok = self.read_json("unidades", "fluxos.json", uf=uf)
        if ok and isinstance(data, dict):
            return data
        return {"uf": uf, "ativo": False, "regras": []}


    def load_unit_jurisdicoes(self, uf: str) -> Dict[str, Dict[str, str]]:
        """Carrega /SIGEAC/unidades/<UF>/jurisdicoes.json (substitui aba Jurisdições do Excel)."""
        data, ok = self.read_json("unidades", "jurisdicoes.json", uf=uf)
        return data if (ok and isinstance(data, dict)) else {}


    def load_unit_produtos_catalogo(self, uf: str) -> List[Dict[str, Any]]:
        """Carrega /SIGEAC/unidades/<UF>/produtos_catalogo.json (substitui aba Prods. Nomes Com.)."""
        data, ok = self.read_json("unidades", "produtos_catalogo.json", uf=uf)
        return data if (ok and isinstance(data, list)) else []

    def save_unit_produtos_catalogo(self, uf: str, lista_produtos: List[Dict[str, Any]], usuario_email: str = "") -> Tuple[bool, str]:
        """Grava /SIGEAC/unidades/<UF>/produtos_catalogo.json via URL_FLOW_ARQUIVOS ou disco local."""
        payload = json.dumps(lista_produtos, ensure_ascii=False, indent=2)
        return self.write_text("unidades", "produtos_catalogo.json", payload, usuario_email=usuario_email, uf=uf)


    def load_unit_empresas_catalogo(self, uf: str) -> List[Dict[str, Any]]:
        """Carrega /SIGEAC/unidades/<UF>/empresas_catalogo.json (empresas cadastradas pela unidade)."""
        data, ok = self.read_json("unidades", "empresas_catalogo.json", uf=uf)
        return data if (ok and isinstance(data, list)) else []

    def save_unit_empresas_catalogo(self, uf: str, lista_empresas: List[Dict[str, Any]], usuario_email: str = "") -> Tuple[bool, str]:
        """Grava /SIGEAC/unidades/<UF>/empresas_catalogo.json via URL_FLOW_ARQUIVOS ou disco local."""
        payload = json.dumps(lista_empresas, ensure_ascii=False, indent=2)
        return self.write_text("unidades", "empresas_catalogo.json", payload, usuario_email=usuario_email, uf=uf)

    def load_unit_vocabulario(self, uf: str) -> Dict[str, List[str]]:
        """Carrega /SIGEAC/unidades/<UF>/vocabulario.json (substitui Tabela de Situações)."""
        data, ok = self.read_json("unidades", "vocabulario.json", uf=uf)
        return data if (ok and isinstance(data, dict)) else {}

    def list_templates_merged(self, uf: str, unit_cfg: Dict[str, Any], tipo: str = "email") -> List[Dict[str, Any]]:
        """
        Retorna catálogo unificado (Local UF + Biblioteca Nacional opt-in) com metadados explícitos:
        - escopo: 'local_unidade' ou 'nacional_referencia'
        - badge: '[SP · Local]' ou '[Ref. Nacional · origem SP]'
        Se a unidade tiver um template local com a mesma chave/código, ambos ficam identificáveis
        (e o local recebe prioridade no carregamento automático).
        """
        cat_nac = self.load_catalogo_nacional()
        items: List[Dict[str, Any]] = []
        id_field = "chave" if tipo == "email" else "codigo"
        local_list = unit_cfg.get("templates_locais_email" if tipo == "email" else "templates_locais_sei") or []
        nac_list = cat_nac.get("templates_email" if tipo == "email" else "templates_sei") or []

        local_ids = set()
        for it in local_list:
            d = dict(it)
            d["escopo_resolvido"] = "unidades"
            d["uf_resolvida"] = str(uf).upper()
            d["badge"] = f"[{str(uf).upper()} · Local]"
            d["uid"] = f"local::{d[id_field]}"
            local_ids.add(d[id_field])
            items.append(d)

        for it in nac_list:
            d = dict(it)
            orig = str(d.get("uf_origem", "NAC")).upper()
            d["escopo_resolvido"] = "biblioteca_nacional"
            d["uf_resolvida"] = ""
            sobrescrito = d[id_field] in local_ids
            suf = " (versão nacional)" if sobrescrito else ""
            d["badge"] = f"[Ref. Nacional · origem {orig}]{suf}"
            d["uid"] = f"nac::{d[id_field]}"
            items.append(d)

        return items

    def list_laudo_blocks_merged(self, uf: str, unit_cfg: Dict[str, Any], tipo_bloco: str = "produto") -> List[Dict[str, Any]]:
        """Lista blocos de Produto ou Bacia mesclando locais da UF + Biblioteca Nacional (opt-in)."""
        cat_nac = self.load_catalogo_nacional()
        chave_unit = "blocos_locais_produto" if tipo_bloco == "produto" else "blocos_locais_bacia"
        chave_nac = "blocos_produto" if tipo_bloco == "produto" else "blocos_bacia"
        out: List[Dict[str, Any]] = []

        for it in (unit_cfg.get(chave_unit) or []):
            d = dict(it)
            d["escopo_resolvido"] = "unidades"
            d["uf_resolvida"] = str(uf).upper()
            d["badge"] = f"[{str(uf).upper()} · Local]"
            d["uid"] = f"local::{d['id']}"
            out.append(d)

        for it in (cat_nac.get(chave_nac) or []):
            d = dict(it)
            orig = str(d.get("uf_origem", "NAC")).upper()
            d["escopo_resolvido"] = "biblioteca_nacional"
            d["uf_resolvida"] = ""
            d["badge"] = f"[Ref. Nacional · origem {orig}]"
            d["uid"] = f"nac::{d['id']}"
            out.append(d)

        return out

    def clone_template_to_unit(
        self,
        item_meta: Dict[str, Any],
        uf_destino: str,
        unit_cfg: Dict[str, Any],
        tipo: str,
        usuario_email: str,
    ) -> Tuple[bool, str, str]:
        """
        Clona um template da biblioteca_nacional/ para /unidades/<UF>/templates/...
        Retorna (ok, mensagem, subcaminho_destino).
        """
        raw, ok = self.read_text(item_meta["escopo_resolvido"], item_meta["arquivo"], uf=item_meta.get("uf_resolvida", ""))
        if not ok or raw is None:
            return False, "Não foi possível ler o template original.", ""

        sub_dest = item_meta["arquivo"]  # mantém templates/emails/... ou templates/sei_html/...
        ok_w, msg_w = self.write_text("unidades", sub_dest, raw, usuario_email=usuario_email, uf=uf_destino)
        if not ok_w:
            return False, msg_w, ""

        # Atualiza config.json da unidade registrando o clone local
        cfg_atual = self.load_unit_config_json(uf_destino) or dict(unit_cfg)
        chave_lst = "templates_locais_email" if tipo == "email" else "templates_locais_sei"
        id_field = "chave" if tipo == "email" else "codigo"
        lst = list(cfg_atual.get(chave_lst) or [])
        novo_item = {
            id_field: item_meta[id_field],
            "id_sei": item_meta.get("id_sei", ""),
            "arquivo": sub_dest,
            "escopo": "local_unidade",
            "uf_origem": uf_destino,
            "clonado_de": item_meta.get("uf_origem", "NAC"),
        }
        if tipo == "email":
            novo_item["nome"] = f"{item_meta.get('nome', '')} ({uf_destino})"
        else:
            novo_item["titulo"] = f"{item_meta.get('titulo', '')} ({uf_destino})"
        lst = [x for x in lst if x.get(id_field) != novo_item[id_field]] + [novo_item]
        cfg_atual[chave_lst] = lst
        import json as _j
        self.write_text("unidades", "config.json", _j.dumps(cfg_atual, ensure_ascii=False, indent=2), usuario_email=usuario_email, uf=uf_destino)
        return True, f"Clonado para unidades/{uf_destino}/{sub_dest} e registrado em config.json!", sub_dest

    def clone_block_to_unit(
        self,
        block_meta: Dict[str, Any],
        uf_destino: str,
        unit_cfg: Dict[str, Any],
        tipo_bloco: str,
        usuario_email: str,
    ) -> Tuple[bool, str]:
        """Clona um bloco de Produto ou Bacia da biblioteca_nacional/ para unidades/<UF>/blocos_local/."""
        data, ok = self.read_json(block_meta["escopo_resolvido"], block_meta["arquivo"], uf=block_meta.get("uf_resolvida", ""))
        if not ok or not isinstance(data, dict):
            return False, "Não foi possível ler o bloco original."
        data["escopo"] = "local_unidade"
        data["clonado_de"] = block_meta.get("uf_origem", "NAC")
        data["uf_origem"] = uf_destino
        sub_dest = f"blocos_local/{tipo_bloco}_{_slugify(block_meta['id'])}.json"
        import json as _j
        ok_w, msg_w = self.write_text("unidades", sub_dest, _j.dumps(data, ensure_ascii=False, indent=2), usuario_email=usuario_email, uf=uf_destino)
        if not ok_w:
            return False, msg_w

        cfg_atual = self.load_unit_config_json(uf_destino) or dict(unit_cfg)
        chave_lst = "blocos_locais_produto" if tipo_bloco == "produto" else "blocos_locais_bacia"
        lst = list(cfg_atual.get(chave_lst) or [])
        novo_meta = {
            "id": block_meta["id"],
            "nome": f"{block_meta.get('nome', block_meta['id'])} ({uf_destino})",
            "arquivo": sub_dest,
            "tipo_bloco": tipo_bloco,
            "escopo": "local_unidade",
            "uf_origem": uf_destino,
            "bacia": block_meta.get("bacia", ""),
            "classe_9966": block_meta.get("classe_9966", ""),
            "clonado_de": block_meta.get("uf_origem", "NAC"),
        }
        lst = [x for x in lst if x.get("id") != novo_meta["id"]] + [novo_meta]
        cfg_atual[chave_lst] = lst
        self.write_text("unidades", "config.json", _j.dumps(cfg_atual, ensure_ascii=False, indent=2), usuario_email=usuario_email, uf=uf_destino)
        return True, f"Bloco clonado para unidades/{uf_destino}/{sub_dest}!"

    def save_new_product_block_to_unit(
        self,
        nome_produto: str,
        bloco_dict: Dict[str, Any],
        uf_destino: str,
        unit_cfg: Dict[str, Any],
        usuario_email: str,
    ) -> Tuple[bool, str]:
        """Grava um novo produto inédito na pasta local da unidade (/unidades/<UF>/blocos_local/)."""
        slug = _slugify(nome_produto)
        sub_dest = f"blocos_local/produto_{slug}.json"
        bloco_dict = dict(bloco_dict)
        bloco_dict.update({"id": slug, "nome": nome_produto, "tipo_bloco": "produto", "escopo": "local_unidade", "uf_origem": uf_destino})
        import json as _j
        ok_w, msg_w = self.write_text("unidades", sub_dest, _j.dumps(bloco_dict, ensure_ascii=False, indent=2), usuario_email=usuario_email, uf=uf_destino)
        if not ok_w:
            return False, msg_w

        cfg_atual = self.load_unit_config_json(uf_destino) or dict(unit_cfg)
        lst = list(cfg_atual.get("blocos_locais_produto") or [])
        novo_meta = {
            "id": slug,
            "nome": nome_produto,
            "arquivo": sub_dest,
            "tipo_bloco": "produto",
            "escopo": "local_unidade",
            "uf_origem": uf_destino,
            "classe_9966": bloco_dict.get("classe_9966", ""),
            "aviso_contexto": "Criado localmente pela unidade.",
        }
        lst = [x for x in lst if x.get("id") != slug] + [novo_meta]
        cfg_atual["blocos_locais_produto"] = lst
        self.write_text("unidades", "config.json", _j.dumps(cfg_atual, ensure_ascii=False, indent=2), usuario_email=usuario_email, uf=uf_destino)
        return True, f"Produto '{nome_produto}' salvo em unidades/{uf_destino}/{sub_dest}!"
