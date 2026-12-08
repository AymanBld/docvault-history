"""
Scenario de demonstration de bout en bout (criteres de succes de la charte) :

  1. soumission de l'agent au noyau, certification et publication (admin) ;
  2. inscription d'une entreprise de test et souscription a DocVault
     -> le noyau appelle /tenant/activate ;
  3. numerisation : depot des documents d'exemple dans l'agent
     (OCR, classification, archivage) ;
  4. facture recue via le noyau : publication d'un objet "facture" sur le
     bus d'echange -> le noyau appelle /exchange/notify -> archivage ;
  5. recherche : la facture est retrouvee par son numero.

Prerequis : DocVault demarre et relie a un Noyau de test avec un compte administrateur.

Usage :
    docker compose exec docvault python scripts/demo_scenario.py --admin-email admin@example.dz
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import uuid
from getpass import getpass
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_samples import SAMPLES  # noqa: E402
from submit_agent import ROOT, publish_agent  # noqa: E402

OK, KO = "\033[32m✔\033[0m", "\033[31m✘\033[0m"


def step(title: str) -> None:
    print(f"\n\033[1m▶ {title}\033[0m")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--noyau", default=os.getenv("NOYAU_URL", "http://host.docker.internal:8000"))
    p.add_argument("--agent", default="http://localhost:8090", help="Adresse de l'agent vue depuis ce poste")
    p.add_argument("--agent-url-from-noyau", default=os.getenv("DOCVAULT_CALLBACK_URL"),
                   help="Adresse de l'agent vue par le noyau")
    p.add_argument("--admin-email", required=True)
    p.add_argument("--admin-password")
    args = p.parse_args()
    admin_password = args.admin_password or getpass("Mot de passe de l'administrateur du Noyau : ").rstrip("\r")

    noyau = httpx.Client(base_url=args.noyau.rstrip("/"), timeout=60)
    agent = httpx.Client(base_url=args.agent.rstrip("/"), timeout=60)

    step("Etat de l'agent")
    health = agent.get("/health").json()
    print(f"  {OK} /health : {health['status']} - OCR {health['data']['composants']['ocr']['detail']}"
          f" - {health['data']['composants']['stockage']['detail']}")

    step("1. Soumission, certification et publication")
    manifest = json.loads((ROOT / "agent.manifest.json").read_text(encoding="utf-8"))
    login = noyau.post("/auth/login", data={"username": args.admin_email, "password": admin_password})
    token = login.raise_for_status().json()["access_token"]
    admin = {"Authorization": f"Bearer {token}"}
    callback_url = args.agent_url_from_noyau or manifest["endpoints"]["base_url"]
    publish_agent(noyau, manifest, callback_url, admin)
    print(f"  {OK} agent '{manifest['slug']}' publie dans le catalogue")

    step("2. Inscription d'une entreprise et souscription")
    suffix = uuid.uuid4().hex[:6]
    company_email, company_password = f"demo-{suffix}@example.dz", secrets.token_urlsafe(24)
    signup = noyau.post("/companies/signup", json={
        "company_name": f"SARL Demo DocVault {suffix}", "sector": "Commerce", "park_size": "petit",
        "admin_email": company_email, "admin_password": company_password, "admin_full_name": "Responsable Demo",
    }).json()
    company_id, user_token = signup["company_id"], signup["access_token"]
    r = noyau.post("/subscriptions", json={"company_id": company_id, "agent_slug": manifest["slug"]})
    if r.status_code != 200:
        print(f"  {KO} souscription refusee : {r.text}")
        return 1
    subs = noyau.get(f"/subscriptions/company/{company_id}").json()
    api_key = next(s["tenant_api_key"] for s in subs if s["status"] == "active")
    tenant = {"Authorization": f"Bearer {api_key}", "X-Tenant-Id": company_id}
    print(f"  {OK} entreprise {company_id[:8]}… souscrite, agent active (statut : "
          f"{agent.get(f'/tenant/{company_id}/status').json()['data']['state']})")

    step("3. Numerisation et archivage des documents d'exemple")
    ids = []
    for name, build in SAMPLES.items():
        r = agent.post("/api/v1/documents", headers=tenant, files=[("files", (name, build(), "application/pdf"))])
        ids.append((name, r.json()["data"]["acceptes"][0]["id"]))
    for name, doc_id in ids:
        for _ in range(120):
            doc = agent.get(f"/api/v1/documents/{doc_id}", headers=tenant).json()["data"]
            if doc["statut"] != "en_traitement":
                break
            time.sleep(1)
        conf = f"{round((doc['confiance'] or 0) * 100)} %"
        print(f"  {OK if doc['statut'] != 'erreur' else KO} {name:36} -> {doc['categorie_libelle']:26} {conf:>6} "
              f"{doc['ocr']['methode']:6} {doc['metadonnees_nombre']:>3} metadonnees  {doc['statut']}")

    step("4. Commande, expedition et facture recues via le bus d'echange du noyau")
    human = {"Authorization": f"Bearer {user_token}"}
    commande = f"CMD-2027-{suffix.upper()}"
    for object_type, external_id, payload in [
        ("commande", commande, {"numero_commande": commande, "montant_total_ht": 45.0, "statut": "confirmee",
                                "client": {"nom": "Societe Dupont"}}),
        ("expedition", f"EXP-{suffix.upper()}", {"numero_expedition": f"EXP-{suffix.upper()}", "reference_commande": commande,
                                                  "transporteur": "Yalidine", "statut": "livree"}),
    ]:
        noyau.post(f"/companies/{company_id}/exchange/{object_type}", headers=human,
                   json={"external_id": external_id, "payload": payload}).raise_for_status()
        print(f"  {OK} objet {object_type} {external_id} publie sur le bus")
    numero = f"FAC-2027-{suffix.upper()}"
    r = noyau.post(f"/companies/{company_id}/exchange/facture", headers=human, json={
        "external_id": numero,
        "payload": {"numero_facture": numero, "reference_commande": commande,
                    "montant_total_ttc": 54.0, "statut_paiement": "en_attente"},
    })
    r.raise_for_status()
    print(f"  {OK} objet facture {numero} publie sur le bus (version {r.json()['version']})")

    step("5. Recherche de la facture archivee")
    started = time.perf_counter()
    found = agent.get("/api/v1/documents", headers=tenant, params={"numero": numero}).json()["data"]
    elapsed = (time.perf_counter() - started) * 1000
    if found["total"] != 1:
        print(f"  {KO} facture introuvable dans l'archive")
        return 1
    doc = found["items"][0]
    print(f"  {OK} {doc['reference']} retrouvee en {elapsed:.0f} ms - statut {doc['statut']} - {doc['montant_affiche']}")
    match = agent.get(f"/api/v1/documents/{doc['id']}/matching", headers=tenant).json()["data"]
    print(f"  {OK if match and match['commande'] and match['expedition'] else KO} rapprochement : commande "
          f"{(match or {}).get('commande', {}) and match['commande']['numero']} / expedition "
          f"{(match or {}).get('expedition', {}) and match['expedition']['statut']}")
    nl = agent.get("/api/v1/documents", headers=tenant, params={"q": "factures de baraka en mars 2026"}).json()["data"]
    print(f"  {OK if nl['total'] else KO} langage naturel « factures de baraka en mars 2026 » : {nl['total']} resultat(s) "
          f"- {', '.join(nl['interpretation'])}")

    public_url = os.getenv("PUBLIC_URL", args.agent)
    print(f"\n\033[1mScenario reussi.\033[0m Interface : {public_url}/ui  "
          f"(connexion : {company_email} / {company_password})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
