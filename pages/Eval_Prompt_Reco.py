import json
import time
from datetime import date

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import streamlit as st

from lib.reco import CRITERES_LABELS, DEFAULT_PROMPT_LEVEL, MODEL, PROMPTS, build_user_message, criterion_score, evaluate
from lib.reco_eval import (
    CAS_LABELLISES, CLASSE_POSITIVE, CLASSES, CRITERES, INVALIDE,
    compute_metrics, date_realisation, pairs_from_results, score_to_class, validate_cases,
)
from lib.secrets import mistral_api_key

PERSONNALISE = "Personnalisé"
ICONES = {"insuffisant": "🔴", "moyen": "🟠", "bon": "🟢", INVALIDE: "⚪"}


def pct(x):
    return "—" if x is None else f"{x:.0%}"


st.title("Évaluation du prompt — Reco")
st.markdown(
    f"""
Cette page mesure la qualité des prompts de la page **Reco** sur un **jeu de recommandations labellisées**.

- Chaque cas est envoyé au modèle `{MODEL}` avec le prompt choisi.
- Le score de chaque critère est converti en classe, selon la grille des prompts :
  **0-3 = insuffisant**, **4-7 = moyen**, **8-10 = bon**.
- Cette classe est comparée au label attendu. Un critère sans label n'est pas compté.

**Métriques**
- **Accuracy** : part des critères classés dans la bonne classe.
- **Précision « insuffisant »** : quand le modèle signale une défaillance (note 0-3), part des cas où c'en est vraiment une.
- **Rappel « insuffisant »** : part des vraies défaillances que le modèle détecte. C'est la métrique clé en audit : une défaillance manquée coûte plus cher qu'une fausse alerte.
- **F1 macro** : moyenne des F1 des trois classes.
- Une réponse sans score exploitable compte comme une erreur (classe « invalide »).
"""
)

# --- Jeu de données ---
with st.expander("Jeu de données labellisé"):
    fichier = st.file_uploader(
        "Remplacer par votre propre jeu (JSON, même format que le fichier téléchargeable ci-dessous)",
        type="json",
    )
    cas_list = CAS_LABELLISES
    if fichier is not None:
        try:
            importe = json.load(fichier)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            st.error(f"Fichier JSON illisible : {e}")
            importe = None
        if importe is not None:
            erreurs = validate_cases(importe)
            if erreurs:
                st.error("Jeu de données invalide, le jeu par défaut est utilisé :\n\n- " + "\n- ".join(erreurs))
            else:
                cas_list = importe
                st.success(f"{len(cas_list)} cas importés.")
    st.download_button(
        "Télécharger le jeu de données (JSON)",
        json.dumps(cas_list, indent=2, ensure_ascii=False),
        file_name="reco_cas_labellises.json",
        mime="application/json",
    )
    st.dataframe(
        pd.DataFrame([
            {
                "Id": c["id"], "Cas": c["titre"],
                **{CRITERES_LABELS[k]: c["attendu"].get(k, "—") for k in CRITERES},
            }
            for c in cas_list
        ]),
        hide_index=True, width="stretch",
    )
    st.caption("« — » : critère non labellisé, donc non compté. Les délais sont exprimés en jours à partir d'aujourd'hui.")

# --- Paramètres ---
st.subheader("Lancer l'évaluation")
options_prompts = list(PROMPTS) + [PERSONNALISE]
niveaux = st.multiselect("Prompts à comparer", options_prompts, default=list(PROMPTS))
prompts = {n: PROMPTS[n] for n in niveaux if n in PROMPTS}
if PERSONNALISE in niveaux:
    prompts[PERSONNALISE] = st.text_area(
        "Prompt personnalisé", PROMPTS[DEFAULT_PROMPT_LEVEL], height=250, key="prompt_personnalise",
        help="Il doit demander le même format JSON que les prompts fournis.",
    )

ids = [c["id"] for c in cas_list]
cas_choisis = st.multiselect(
    "Cas à évaluer", ids, default=ids,
    format_func=lambda i: f"{i} : {next(c['titre'] for c in cas_list if c['id'] == i)}",
)
repetitions = st.columns(3)[0].number_input(
    "Répétitions par cas", min_value=1, max_value=5, value=1,
    help="Au-delà de 1, la page mesure aussi la stabilité des notes (écart-type).",
)
nb_appels = len(prompts) * len(cas_choisis) * repetitions
st.caption(
    f"{nb_appels} appels à l'API au minimum (plus les relances si le JSON est invalide). "
    "Compter quelques secondes par appel."
)

if st.button("Lancer l'évaluation", type="primary", disabled=nb_appels == 0):
    api_key = mistral_api_key()
    today = date.today()
    selection = [c for c in cas_list if c["id"] in cas_choisis]
    resultats = []
    barre = st.progress(0.0, text="Évaluation en cours…")
    fait = 0
    for niveau, system_prompt in prompts.items():
        for cas in selection:
            user_message = build_user_message(
                cas["constat"], cas["recommandation"], date_realisation(cas, today),
                cas["niveau_criticite"], cas["responsable"], cas["livrables"], today=today,
            )
            for rep in range(1, repetitions + 1):
                debut = time.perf_counter()
                erreur, evaluation = None, {"result": None, "raw": "", "appels": 0}
                try:
                    evaluation = evaluate(api_key, user_message, system_prompt)
                except requests.exceptions.HTTPError as e:
                    if e.response is not None and e.response.status_code in (401, 403):
                        barre.empty()
                        st.error(f"Clé Mistral refusée ({e.response.status_code}) : évaluation interrompue.")
                        st.stop()
                    erreur = str(e)
                except requests.exceptions.RequestException as e:
                    erreur = str(e)
                result = evaluation["result"]
                criteres = result.get("criteres") if isinstance(result, dict) else None
                criteres = criteres if isinstance(criteres, dict) else {}
                resultats.append({
                    "niveau": niveau,
                    "id": cas["id"],
                    "titre": cas["titre"],
                    "repetition": rep,
                    "attendu": cas["attendu"],
                    "scores": {k: criterion_score(result, k) for k in CRITERES},
                    "justifications": {
                        k: str(criteres[k].get("justification", "")) if isinstance(criteres.get(k), dict) else ""
                        for k in CRITERES
                    },
                    "appels": evaluation["appels"],
                    "json_valide": result is not None,
                    "latence": time.perf_counter() - debut,
                    "erreur": erreur,
                    "raw": evaluation["raw"],
                })
                fait += 1
                barre.progress(fait / nb_appels, text=f"Évaluation en cours… {fait}/{nb_appels}")
    barre.empty()
    st.session_state["eval_reco"] = {"resultats": resultats, "repetitions": repetitions, "date": today.isoformat()}

# --- Résultats ---
run = st.session_state.get("eval_reco")
if not run:
    st.info("Lancez une évaluation pour voir les résultats.")
    st.stop()

resultats = run["resultats"]
niveaux_run = list(dict.fromkeys(r["niveau"] for r in resultats))
par_niveau = {n: [r for r in resultats if r["niveau"] == n] for n in niveaux_run}
metriques = {n: compute_metrics(pairs_from_results(rs)) for n, rs in par_niveau.items()}

st.subheader("Résultats")
st.caption(f"Évaluation du {run['date']} : {len(resultats)} réponses, {run['repetitions']} répétition(s) par cas.")


def ecart_type_moyen(rs):
    """Écart-type moyen des scores d'un même cas et critère entre les répétitions."""
    groupes = {}
    for r in rs:
        for k, s in r["scores"].items():
            if s is not None:
                groupes.setdefault((r["id"], k), []).append(s)
    ecarts = [pd.Series(v).std(ddof=0) for v in groupes.values() if len(v) > 1]
    return sum(ecarts) / len(ecarts) if ecarts else None


synthese = []
for n, m in metriques.items():
    rs = par_niveau[n]
    ligne = {
        "Prompt": n,
        "Accuracy": pct(m["accuracy"]),
        "Précision « insuffisant »": pct(m["positive"]["precision"]),
        "Rappel « insuffisant »": pct(m["positive"]["rappel"]),
        "F1 « insuffisant »": pct(m["positive"]["f1"]),
        "F1 macro": pct(m["macro"]["f1"]),
        "JSON valide du 1er coup": pct(sum(r["json_valide"] and r["appels"] == 1 for r in rs) / len(rs)),
        "Réponses inexploitables": pct(sum(not r["json_valide"] for r in rs) / len(rs)),
        "Latence moyenne": f"{sum(r['latence'] for r in rs) / len(rs):.1f} s",
    }
    if run["repetitions"] > 1:
        et = ecart_type_moyen(rs)
        ligne["Écart-type moyen des notes"] = "—" if et is None else f"{et:.2f}"
    synthese.append(ligne)
st.dataframe(pd.DataFrame(synthese), hide_index=True, width="stretch")

graph = pd.DataFrame([
    {"Prompt": n, "Métrique": label, "Valeur": valeur}
    for n, m in metriques.items()
    for label, valeur in [
        ("Accuracy", m["accuracy"]),
        ("Précision « insuffisant »", m["positive"]["precision"]),
        ("Rappel « insuffisant »", m["positive"]["rappel"]),
        ("F1 macro", m["macro"]["f1"]),
    ]
    if valeur is not None
])
if not graph.empty:
    fig = px.bar(graph, x="Métrique", y="Valeur", color="Prompt", barmode="group", text_auto=".0%")
    fig.update_layout(yaxis_tickformat=".0%", yaxis_range=[0, 1.05], legend_title_text="", height=380)
    st.plotly_chart(fig, width="stretch")

tab_crit, tab_conf, tab_detail = st.tabs(["Par critère", "Matrice de confusion", "Détail des cas"])

with tab_crit:
    st.markdown("Accuracy et rappel « insuffisant » par critère : ils montrent quelles règles le modèle applique mal.")
    lignes = []
    for k in CRITERES:
        ligne = {"Critère": CRITERES_LABELS[k]}
        for n, rs in par_niveau.items():
            m = compute_metrics(pairs_from_results(rs, critere=k))
            ligne[f"{n} — accuracy"] = pct(m["accuracy"])
            ligne[f"{n} — rappel « insuffisant »"] = pct(m["positive"]["rappel"])
        lignes.append(ligne)
    st.dataframe(pd.DataFrame(lignes), hide_index=True, width="stretch")
    st.caption("« — » : aucun cas labellisé de cette classe pour ce critère.")

with tab_conf:
    c1, c2 = st.columns(2)
    niveau_conf = c1.selectbox("Prompt", niveaux_run, key="conf_niveau")
    critere_conf = c2.selectbox(
        "Critère", ["Tous"] + CRITERES, key="conf_critere",
        format_func=lambda k: k if k == "Tous" else CRITERES_LABELS[k],
    )
    m = compute_metrics(pairs_from_results(par_niveau[niveau_conf], None if critere_conf == "Tous" else critere_conf))
    colonnes = CLASSES + [INVALIDE]
    z = [[m["confusion"][a][p] for p in colonnes] for a in CLASSES]
    fig = go.Figure(go.Heatmap(
        z=z, x=[f"prédit : {p}" for p in colonnes], y=[f"attendu : {a}" for a in CLASSES],
        text=z, texttemplate="%{text}", colorscale="Blues", showscale=False,
    ))
    fig.update_layout(yaxis_autorange="reversed", height=320, margin=dict(t=20))
    st.plotly_chart(fig, width="stretch")
    st.dataframe(
        pd.DataFrame([
            {"Classe": c, "Précision": pct(v["precision"]), "Rappel": pct(v["rappel"]), "F1": pct(v["f1"]), "Support": v["support"]}
            for c, v in m["par_classe"].items()
        ]),
        hide_index=True, width="stretch",
    )
    st.caption("Diagonale : bonnes classifications. Ligne « attendu : insuffisant » hors diagonale : défaillances manquées.")

with tab_detail:
    niveau_det = st.selectbox("Prompt", niveaux_run, key="detail_niveau")
    seulement_erreurs = st.checkbox("N'afficher que les erreurs")
    lignes = []
    for r in par_niveau[niveau_det]:
        for k, attendu in r["attendu"].items():
            score = r["scores"].get(k)
            predit = score_to_class(score)
            if seulement_erreurs and predit == attendu:
                continue
            lignes.append({
                "Cas": f"{r['id']} : {r['titre']}" + (f" (#{r['repetition']})" if run["repetitions"] > 1 else ""),
                "Critère": CRITERES_LABELS[k],
                "Attendu": f"{ICONES[attendu]} {attendu}",
                "Prédit": f"{ICONES[predit]} {predit}" + ("" if score is None else f" ({score})"),
                "OK": "✅" if predit == attendu else "❌",
                "Justification du modèle": r["justifications"].get(k) or r["erreur"] or "",
            })
    if lignes:
        st.dataframe(pd.DataFrame(lignes), hide_index=True, width="stretch")
    else:
        st.success("Aucune erreur pour ce prompt.")
    inexploitables = [r for r in par_niveau[niveau_det] if not r["json_valide"]]
    if inexploitables:
        with st.expander(f"Réponses inexploitables ({len(inexploitables)})"):
            for r in inexploitables:
                st.markdown(f"**{r['id']} : {r['titre']}**" + (f" — erreur : {r['erreur']}" if r["erreur"] else ""))
                st.code(r["raw"] or "(réponse vide)")

st.download_button(
    "Télécharger les résultats bruts (JSON)",
    json.dumps(run, indent=2, ensure_ascii=False),
    file_name=f"eval_prompt_reco_{run['date']}.json",
    mime="application/json",
)
