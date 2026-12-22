"""Gerador de Pacote Estruturado para o Microsoft Copilot Corporativo (com trava anti-alucinação)."""

from typing import Any, Dict, List


def build_copilot_prompt_analise(
    inc: Dict[str, Any],
    risk: Dict[str, Any],
    licenca: Dict[str, Any],
    alertas: List[str],
    trecho_relatorio: str,
) -> str:
    """Gera prompt pronto para colar no Copilot Corporativo (@ibama.gov.br com escudo verde EDP)."""
    alertas_txt = "\n".join(f"- {a}" for a in alertas) if alertas else "- Nenhuma pendência automática detectada."
    lo_txt = (
        f"{licenca.get('nro_lo')} | Cond. Comunicação: {licenca.get('cond_comunicacao')} | Cond. Relatório: {licenca.get('cond_relatorio')}"
        if licenca else "Licença não cadastrada no catálogo local."
    )
    return f"""ATUE COMO ANALISTA AMBIENTAL DO NUPAEM (IBAMA).
Regra de segurança técnica: NÃO altere, arredonde nem invente números, datas, coordenadas, números SEI ou nomes de empresas. Use estritamente os fatos verificados abaixo.

=== FATOS VERIFICADOS PELO SISTEMA (IMUTÁVEIS) ===
- Processo SEI: {inc.get('processo_tramitacao_sei') or inc.get('processo_sei')}
- SIEMA: {inc.get('nro_siema')} (Validação: {inc.get('validacao')})
- Data do Incidente: {inc.get('data_incidente')}
- Empresa / CNPJ: {inc.get('empresa')} ({inc.get('cnpj')})
- Licença Federal: {lo_txt}
- Origem / Local: {inc.get('origem')} — {inc.get('municipio')}/SP ({inc.get('localidade')}) | Lat {inc.get('lat_dec')}, Lon {inc.get('lon_dec')}
- Produto: {inc.get('produto_harmonizado') or inc.get('residuo_potencial')} | ONU: {inc.get('nro_onu') or 'Não ONU'} | Quantidade: {inc.get('quantidade')} {inc.get('unidade')}
- Classificação de Risco ({risk.get('motor')}): {risk.get('nivel_risco')} (Score: {risk.get('score')})
- Justificativas da Matriz: {'; '.join(risk.get('justificativas', []))}

=== ALERTAS DE AUDITORIA IDENTIFICADOS AUTOMATICAMENTE ===
{alertas_txt}

=== EXTRATO DOS DOCUMENTOS DOS AUTOS ===
{trecho_relatorio[:7000]}

=== TAREFA ===
Redija exclusivamente os 4 blocos abaixo em linguagem técnica formal do IBAMA (português brasileiro), prontos para colar na Informação Técnica:
1. **Síntese das Causas e Ações de Resposta** (avaliar contenção, recolhimento, MTR e CDR/CDF; apontar contradições se houver);
2. **Caracterização da Área e Conformidade com a Licença** (diferenciar APA de APP; apontar eventual descumprimento de prazo da LO);
3. **Conclusão Técnica** (sugerir arquivamento, reiteração por ofício ou encaminhamento para fiscalização/DILIC);
4. **Manifestação expressa quanto ao SIEMA** (indicar claramente à CENEAC se recomenda validação do SIEMA ou reclassificação como 'Não Acidente').
"""


def build_copilot_prompt_novo_produto_laudo(nome_produto: str, texto_fispq: str) -> str:
    """Prompt para criar apenas o Bloco 3 (Produto) de um produto inédito no Construtor Modular de Laudos."""
    return f"""ATUE COMO ANALISTA AMBIENTAL DO NUPAEM (IBAMA) ESPECIALISTA EM EMERGÊNCIAS OFFSHORE (LEI 9.966/2000 E DECRETO 4.136/2002).
Com base estritamente na FDS/FISPQ abaixo do produto "{nome_produto}", redija os 4 subitens modulares abaixo em HTML limpo (<p class="Texto_Justificado">...) para inclusão na Biblioteca de Laudos do NUPAEM:

1. **2.2 Tipo de produto** (composição química, características físico-químicas, classificação Lei 9.966/2000 — A/B/C/D/OS, bioacumulação log Pow/BCF e persistência);
2. **2.3 Interação com o ambiente marinho** (ecotoxicidade aquática aguda/crônica conforme Seção 12 da FDS: CL50, CE50, biodegradabilidade);
3. **2.4 Dispersão** (solubilidade, densidade, comportamento na coluna d'água/superfície e avaliação técnica de recolhimento vs. dispersão natural);
4. **2.6 Dimensão do dano ambiental** (síntese objetiva do potencial lesivo à biota marinha).

NÃO invente valores numéricos que não constem na FDS abaixo; indique "[Confirmar na FDS]" caso algum dado esteja ausente.

=== TEXTO DA FDS / FISPQ ===
{texto_fispq[:8000]}
"""
