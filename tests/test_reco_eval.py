import json
from datetime import date

import pytest

from lib.reco import build_user_message, compute_global_score, criterion_score, evaluate, parse_response
from lib.reco_eval import (
    CAS_LABELLISES, CLASSES, CRITERES, INVALIDE,
    compute_metrics, date_realisation, pairs_from_results, score_to_class, validate_cases,
)


# --- lib.reco ---

@pytest.mark.parametrize("raw", [
    '{"a": 1}', '```json\n{"a": 1}\n```', 'Voici :\n{"a": 1}\nFin', '  {"a": 1}  ',
])
def test_parse_response_tolerant(raw):
    assert parse_response(raw) == {"a": 1}


@pytest.mark.parametrize("raw", ['{"a": "coupé', "", None, "[1, 2]", "pas de json"])
def test_parse_response_invalide(raw):
    assert parse_response(raw) is None


def test_criterion_score():
    result = {"criteres": {"delais": {"score": 7}, "coherence": {"score": "8"}, "livrables": {"score": True}}}
    assert criterion_score(result, "delais") == 7
    assert criterion_score(result, "coherence") is None
    assert criterion_score(result, "livrables") is None
    assert criterion_score(result, "responsable") is None
    assert criterion_score(None, "delais") is None
    assert criterion_score({"criteres": []}, "delais") is None


def test_compute_global_score():
    assert compute_global_score({"a": {"score": 7}, "b": {"score": 8}, "c": {"score": "x"}}) == 7.5
    assert compute_global_score({}) is None


def test_build_user_message_delai():
    msg = json.loads(build_user_message("c", "r", "2027-01-31", "1 - Urgent", "X", ["L1"], today=date(2027, 1, 1)))
    assert msg["delai_jours"] == 30 and msg["date_du_jour"] == "2027-01-01" and msg["livrables"] == ["L1"]
    msg = json.loads(build_user_message("c", "r", "pas une date", "1", "X", [], today=date(2027, 1, 1)))
    assert msg["delai_jours"] is None


def test_evaluate_relance_jusqu_a_json_valide():
    reponses = iter([('{"coupé', "stop"), ('{"criteres": {}}', "stop")])
    out = evaluate("cle", "msg", "prompt", call=lambda *a: next(reponses))
    assert out["result"] == {"criteres": {}} and out["appels"] == 2


def test_evaluate_abandon_apres_n_essais():
    out = evaluate("cle", "msg", "prompt", attempts=3, call=lambda *a: ("pas du json", "stop"))
    assert out["result"] is None and out["appels"] == 3 and out["raw"] == "pas du json"


# --- lib.reco_eval ---

@pytest.mark.parametrize("score, classe", [
    (0, "insuffisant"), (3, "insuffisant"), (3.5, "insuffisant"), (4, "moyen"), (7, "moyen"),
    (7.9, "moyen"), (8, "bon"), (10, "bon"),
    (None, INVALIDE), (11, INVALIDE), (-1, INVALIDE), ("8", INVALIDE), (True, INVALIDE),
])
def test_score_to_class(score, classe):
    assert score_to_class(score) == classe


def test_metrics_parfaites():
    m = compute_metrics([("bon", "bon"), ("moyen", "moyen"), ("insuffisant", "insuffisant")])
    assert m["accuracy"] == 1
    assert m["positive"] == {"precision": 1, "rappel": 1, "f1": 1, "support": 1}
    assert m["macro"]["f1"] == 1


def test_metrics_calcul_a_la_main():
    pairs = [
        ("insuffisant", "insuffisant"),  # TP
        ("insuffisant", "moyen"),        # FN
        ("insuffisant", INVALIDE),       # FN (réponse inexploitable)
        ("bon", "insuffisant"),          # FP
        ("bon", "bon"),
        ("moyen", "moyen"),
    ]
    m = compute_metrics(pairs)
    assert m["n"] == 6
    assert m["accuracy"] == pytest.approx(3 / 6)
    pos = m["positive"]
    assert pos["precision"] == pytest.approx(1 / 2)
    assert pos["rappel"] == pytest.approx(1 / 3)
    assert pos["f1"] == pytest.approx(2 * (1 / 2) * (1 / 3) / (1 / 2 + 1 / 3))
    assert pos["support"] == 3
    assert m["confusion"]["insuffisant"] == {"insuffisant": 1, "moyen": 1, "bon": 0, INVALIDE: 1}
    assert m["par_classe"]["moyen"]["precision"] == pytest.approx(1 / 2)


def test_metrics_sans_denominateur():
    m = compute_metrics([("bon", "bon")])
    assert m["positive"]["precision"] is None and m["positive"]["rappel"] is None
    assert m["macro"]["f1"] == 1  # seules les classes présentes comptent
    assert compute_metrics([])["accuracy"] is None


def test_pairs_from_results_ignore_criteres_non_labellises():
    resultats = [{"attendu": {"delais": "bon", "livrables": "insuffisant"},
                  "scores": {"delais": 9, "livrables": None, "coherence": 2}}]
    assert sorted(pairs_from_results(resultats)) == [("bon", "bon"), ("insuffisant", INVALIDE)]
    assert pairs_from_results(resultats, critere="delais") == [("bon", "bon")]


def test_jeu_par_defaut_valide_et_equilibre():
    assert validate_cases(CAS_LABELLISES) == []
    labels = [(k, v) for c in CAS_LABELLISES for k, v in c["attendu"].items()]
    # chaque critère a au moins une défaillance à détecter
    assert {k for k, v in labels if v == "insuffisant"} == set(CRITERES)
    assert {v for _k, v in labels} == set(CLASSES)


def test_date_realisation():
    cas = {"delai_jours": -30}
    assert date_realisation(cas, today=date(2027, 1, 31)) == "2027-01-01"


def test_validate_cases_erreurs():
    assert validate_cases([]) and validate_cases({"id": 1})
    cas = dict(CAS_LABELLISES[0])
    erreurs = validate_cases([cas, dict(cas)])
    assert any("double" in e for e in erreurs)
    erreurs = validate_cases([{**cas, "attendu": {"inconnu": "bon", "delais": "excellent"}}])
    assert any("critère inconnu" in e for e in erreurs) and any("classe inconnue" in e for e in erreurs)
    sans_titre = {k: v for k, v in cas.items() if k != "titre"}
    assert any("titre" in e for e in validate_cases([sans_titre]))
    assert any("entier" in e for e in validate_cases([{**cas, "delai_jours": "90"}]))
