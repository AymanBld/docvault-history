"""
Soumet l'agent DocVault au noyau (DEVELOPER_INSTRUCTIONS, etape 8).

Pourquoi ce script plutot que `curl -d @agent.manifest.json` ?
La route POST /agents/submit du noyau attend le modele
`AgentManifestSubmission` (champs a plat : developer_email, base_url,
manifest...), alors que agent.manifest.json suit la structure du contrat
(developer.email, endpoints.base_url). Ce script fait la correspondance
sans modifier le noyau.

Usage :
    docker compose exec docvault python scripts/submit_agent.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def build_submission(manifest: dict, base_url: str | None) -> dict:
    if base_url:
        manifest = {**manifest, "endpoints": {**manifest["endpoints"], "base_url": base_url}}
    return {
        "slug": manifest["slug"],
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest["description"],
        "filiere": manifest["filiere"],
        "category": manifest["category"],
        "developer_email": manifest["developer"]["email"],
        "team_name": manifest.get("team_name"),
        "base_url": manifest["endpoints"]["base_url"],
        "pricing_model": manifest.get("pricing_model", "flat_monthly"),
        "price": manifest.get("price", 0),
        "manifest": manifest,
        "produces": manifest.get("produces", []),
        "consumes": manifest.get("consumes", []),
    }


def publish_agent(noyau: httpx.Client, manifest: dict, base_url: str, admin: dict) -> str:
    agents = noyau.get("/admin/agents", headers=admin).raise_for_status().json()
    agent = next((row for row in agents if row["slug"] == manifest["slug"]), None)
    if agent is None:
        submitted = noyau.post("/agents/submit", json=build_submission(manifest, base_url)).raise_for_status().json()
        agent_id, status = submitted["agent_id"], submitted["status"]
    else:
        agent_id, status = agent["id"], agent["status"]
        if agent["base_url"].rstrip("/") != base_url.rstrip("/"):
            raise ValueError("DocVault est déjà enregistré à une autre URL. Vérifiez DOCVAULT_CALLBACK_URL et la fiche du Noyau.")

    if status != "published":
        path = f"/admin/agents/{agent_id}"
        if status != "certified":
            noyau.post(f"{path}/certify", headers=admin).raise_for_status()
        noyau.post(f"{path}/publish", headers=admin).raise_for_status()
    return agent_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--noyau", default=os.getenv("NOYAU_URL", "http://host.docker.internal:8000"), help="URL du noyau")
    parser.add_argument("--base-url", default=os.getenv("DOCVAULT_CALLBACK_URL"), help="Adresse de l'agent vue par le noyau")
    parser.add_argument("--manifest", default=str(ROOT / "agent.manifest.json"))
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    payload = build_submission(manifest, args.base_url)
    response = httpx.post(f"{args.noyau.rstrip('/')}/agents/submit", json=payload, timeout=15)
    print(f"HTTP {response.status_code}")
    print(json.dumps(response.json(), indent=2, ensure_ascii=False))
    return 0 if response.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
