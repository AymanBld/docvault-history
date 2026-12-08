"""
Genere des documents d'entreprise algeriens FICTIFS pour la demonstration :
PDF natifs (avec couche texte) et PDF "scannes" (image seule, legerement
inclinee et bruitee) pour mettre l'OCR Tesseract a l'epreuve.

Usage :
    python scripts/generate_samples.py [dossier]     (par defaut : samples/)

Tous les noms, numeros (NIF, NIS, RC...) et montants sont inventes.
"""
from __future__ import annotations

import io
import random
import sys
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent

FACTURE = """SARL EL BARAKA DISTRIBUTION
Distribution de materiel informatique - Capital social : 1 000 000,00 DA
Cite 200 logements, Bab Ezzouar, Alger - Tel : 023 45 67 89
RC N : 16/00-0123456 B 19     NIF : 001916012345678
NIS : 001916010012345         AI : 16012345678

FACTURE N : FAC-2026-0145
Alger, le 12/03/2026

Client : EURL NOUR INFORMATIQUE
12 rue Larbi Ben M'hidi, Oran
NIF : 000216098765432     RC : 31/00-0987654 B 21

Designation                     Qte    Prix unitaire HT     Montant HT
Ordinateur portable 15"           2         85 000,00        170 000,00
Imprimante laser                  1         30 000,00         30 000,00

Total HT : 200 000,00 DA
TVA 19% : 38 000,00 DA
Total TTC : 238 000,00 DA

Arretee la presente facture a la somme de : deux cent trente-huit mille dinars algeriens
Mode de paiement : Virement bancaire - RIB : 00100123030000012345

Cachet et signature"""

FACTURE_ESPECES = """ETS BOUZID ET FILS
Commerce de gros de fournitures de bureau
Rue des Freres Bouadou, Blida - Tel : 025 41 22 33
RC N : 09/00-0456789 A 15   NIF : 000909045678901   NIS : 000909010045678   AI : 09045678901

FACTURE N : 2026/0087
Blida, le 03/02/2026
Client : SARL NOUR SERVICES

Designation              Qte   Prix unitaire HT   Montant HT
Ramette papier A4         50        650,00          32 500,00
Classeurs                 20        250,00           5 000,00

Total HT : 37 500,00 DA
TVA 19% : 7 125,00 DA
Droit de timbre : 446,25 DA
Total TTC : 45 071,25 DA
Arretee la presente facture a la somme de : quarante-cinq mille soixante et onze dinars algeriens et vingt-cinq centimes
Mode de paiement : Especes"""

PROFORMA = """SARL TECHNO SERVICES
RC N : 16/00-0555555 B 20   NIF : 001916055555555
FACTURE PROFORMA N : PF-2026-031
Alger, le 20/02/2026
Client : EPE SONELGAZ DISTRIBUTION
Designation : Maintenance annuelle du parc informatique
Total HT : 450 000,00 DA
TVA 19% : 85 500,00 DA
Total TTC : 535 500,00 DA
Validite de l'offre : 30 jours"""

CONTRAT_CDD = """CONTRAT DE TRAVAIL A DUREE DETERMINEE
Conformement a la loi n 90-11 du 21 avril 1990 relative aux relations de travail

Entre les soussignes :
SARL TECHNO SERVICES, sise a Hydra, Alger, representee par son gerant,
ci-apres denommee l'employeur, d'une part,
Et
Monsieur BENALI Karim, demeurant a Oran, ci-apres denomme le salarie, d'autre part,

Il a ete convenu ce qui suit :
Article 1 : Objet
Le present contrat a pour objet le recrutement du salarie en qualite de technicien de maintenance.
Article 2 : Duree
Le present contrat est conclu pour une duree de 12 mois a compter du 01/02/2026.
Article 3 : Periode d'essai de 3 mois
Article 4 : Remuneration
Le salaire mensuel de base est fixe a 65 000,00 DA.
Article 5 : Litiges
Tout litige sera soumis au tribunal de Sidi M'hamed.

Fait a Alger, le 25/01/2026, en deux exemplaires.
L'employeur                       Le salarie
Lu et approuve                    Lu et approuve"""

BAIL = """CONTRAT DE BAIL COMMERCIAL
Entre les soussignes : Monsieur HADDAD Ali, proprietaire, ci-apres denomme le bailleur, d'une part
et la SARL NOUR SERVICES, ci-apres denommee le preneur, d'autre part
Objet : location d'un local commercial sis a Blida, cite 50 logements
Le loyer mensuel est fixe a 80 000 DA, payable d'avance.
Le bail est consenti pour une duree de 3 ans a compter du 01/01/2024.
Il est renouvelable par tacite reconduction.
Fait a Blida le 20/12/2023
Signature des parties"""

ATTESTATION = """REPUBLIQUE ALGERIENNE DEMOCRATIQUE ET POPULAIRE
Caisse Nationale des Assurances Sociales des travailleurs salaries - CNAS
Agence de Blida

ATTESTATION DE MISE A JOUR
N : 2026/0456

Nous attestons que l'employeur SARL NOUR SERVICES,
immatricule sous le numero 09123456, est a jour de ses cotisations.

Valable jusqu'au 30/06/2026
Fait a Blida, le 05/01/2026"""

BON_COMMANDE = """SARL NOUR SERVICES
BON DE COMMANDE N : BC-2026-077
Date : 15/02/2026
Fournisseur : ETS BOUZID ET FILS
Designation               Quantite commandee
Ramette papier A4                50
Classeurs                        20
Date de livraison souhaitee : 20/02/2026
Visa du responsable"""

PAIE = """SARL TECHNO SERVICES
BULLETIN DE PAIE
Periode : janvier 2026
Matricule : 0042    Nom et prenom : BENALI Karim
Salaire de base                 65 000,00
Prime de rendement               5 000,00
Retenue SS 9%                    6 300,00
IRG                              7 200,00
Net a payer                     56 500,00"""


def text_pdf(text: str, fontsize: float = 10) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(fitz.Rect(50, 50, 545, 800), text, fontsize=fontsize, fontname="cour")
    data = doc.tobytes()
    doc.close()
    return data


def scanned_pdf(text: str, seed: int = 0) -> bytes:
    """Simule un scan : rendu raster, legere rotation, flou et bruit, aucune couche texte."""
    rng = random.Random(seed)
    src = fitz.open(stream=text_pdf(text, 10.5), filetype="pdf")
    pix = src[0].get_pixmap(dpi=220)
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    img = img.rotate(rng.uniform(-0.8, 0.8), expand=False, fillcolor=255).filter(ImageFilter.GaussianBlur(0.4))
    noise = Image.effect_noise(img.size, 12).convert("L")
    img = Image.blend(img, noise, 0.06)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    out = fitz.open()
    page = out.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=buf.getvalue())
    data = out.tobytes(deflate=True)
    out.close()
    src.close()
    return data


SAMPLES = {
    "facture_el_baraka_native.pdf": lambda: text_pdf(FACTURE),
    "facture_bouzid_especes_scan.pdf": lambda: scanned_pdf(FACTURE_ESPECES, 1),
    "proforma_techno_services.pdf": lambda: text_pdf(PROFORMA),
    "contrat_cdd_benali_scan.pdf": lambda: scanned_pdf(CONTRAT_CDD, 2),
    "bail_commercial_blida.pdf": lambda: text_pdf(BAIL),
    "attestation_cnas_scan.pdf": lambda: scanned_pdf(ATTESTATION, 3),
    "bon_commande_bc_077.pdf": lambda: text_pdf(BON_COMMANDE),
    "bulletin_paie_janvier.pdf": lambda: text_pdf(PAIE),
}


def main() -> None:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "samples"
    target.mkdir(parents=True, exist_ok=True)
    for name, build in SAMPLES.items():
        (target / name).write_bytes(build())
        print(f"  {name}")
    print(f"{len(SAMPLES)} documents fictifs generes dans {target}")


if __name__ == "__main__":
    main()
