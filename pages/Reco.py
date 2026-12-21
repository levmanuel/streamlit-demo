import streamlit as st

from lib.reco import (
    CRITERES_LABELS, DEFAULT_PROMPT_LEVEL, MAX_PARSE_ATTEMPTS, PROMPTS,
    build_user_message, compute_global_score, evaluate,
)
from lib.secrets import mistral_api_key
import requests
import html
from datetime import date, timedelta

MISTRAL_API_KEY = mistral_api_key()


def validate_date(date_str):
    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        return "Format de date invalide (attendu : AAAA-MM-JJ)."
    if d > date.today() + timedelta(days=365):
        return f"La date dépasse un an ({d}) — le critère 'délais' sera pénalisé."
    if d < date.today():
        return "La date de réalisation est dans le passé."
    return None


# --- UI ---
st.title("Évaluation de Recommandation d'Audit")

niveau_prompt = st.selectbox(
    "Niveau de prompt",
    list(PROMPTS),
    index=list(PROMPTS).index(DEFAULT_PROMPT_LEVEL),
    help="Simple : court, le modèle juge librement. Standard : grille de notation détaillée. "
         "Strict : grille courte avec des notes maximales chiffrées, le plus adapté à un petit modèle.",
)
with st.expander("Prompt système (modifiable)"):
    # Une clé par niveau : changer de niveau recharge le prompt correspondant.
    system_prompt = st.text_area(
        "Prompt système", PROMPTS[niveau_prompt], height=300,
        label_visibility="collapsed", key=f"prompt_{niveau_prompt}",
    )

constat = st.text_area(
    "Constat",
    "Les contrôles d'accès aux données sensibles ne sont pas documentés systématiquement, "
    "ce qui pourrait conduire à des accès non autorisés.",
)
recommandation = st.text_area(
    "Recommandation",
    "Mettre en place une procédure formelle de documentation et de revue périodique "
    "des droits d'accès aux données sensibles.",
)

date_realisation = st.text_input("Date de réalisation (AAAA-MM-JJ)", "2027-04-19")
date_warning = validate_date(date_realisation)
if date_warning:
    st.warning(date_warning)

criticite = st.selectbox("Niveau de criticité", ["1 - Urgent", "2 - Moyen", "3 - Conseil"])
responsable = st.text_input("Responsable", "Alice Dupont, stagiaire IT")
livrables = st.text_area(
    "Livrables",
    "- Procédure documentée de gestion des droits d'accès\n"
    "- Tableau de suivi des revues trimestrielles\n"
    "- Rapport d'audit interne validant l'implémentation",
)

if st.button("Évaluer"):
    user_message = build_user_message(
        constat, recommandation, date_realisation, criticite, responsable,
        [l.strip("- ").strip() for l in livrables.splitlines() if l.strip()],
    )

    with st.spinner("Analyse en cours…"):
        try:
            evaluation = evaluate(MISTRAL_API_KEY, user_message, system_prompt)
        except requests.exceptions.Timeout:
            st.error("L'API Mistral n'a pas répondu dans les 30 secondes.")
            st.stop()
        except requests.exceptions.RequestException as e:
            st.error(f"Erreur API : {e}")
            st.stop()
    result, raw, finish_reason = evaluation["result"], evaluation["raw"], evaluation["finish_reason"]

    if result is None:
        if finish_reason == "length":
            st.error("La réponse du modèle a été tronquée (limite de longueur atteinte) : le JSON est incomplet.")
        else:
            st.error(
                f"La réponse de l'API n'est pas au format JSON attendu après {MAX_PARSE_ATTEMPTS} essais "
                f"(finish_reason : {finish_reason})."
            )
        st.code(raw or "(réponse vide)")
        st.stop()

    st.subheader("Résultats")

    criteres = result.get("criteres", {})
    if not isinstance(criteres, dict):
        criteres = {}

    score_global = compute_global_score(criteres)
    color = "#28a745" if score_global is not None and score_global >= 7 else \
            "#ffc107" if score_global is not None and score_global >= 4 else "#dc3545"
    score_txt = "N/A" if score_global is None else str(score_global)
    st.markdown(
        f"<h2 style='color:{color}'>Score global : {html.escape(score_txt)}/10</h2>",
        unsafe_allow_html=True,
    )

    if criteres:
        st.subheader("Détail par critère")
        rows = []
        for key, label in CRITERES_LABELS.items():
            c = criteres.get(key, {})
            rows.append({"Critère": label, "Score": f"{c.get('score', '?')}/10", "Justification": c.get("justification", "")})
        st.table(rows)

    synthese = result.get("synthese")
    if synthese:
        st.subheader("Synthèse")
        st.write(synthese)
