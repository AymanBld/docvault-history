"""
Traduction de l'interface : francais (reference), arabe (de droite a gauche), anglais.

Les gabarits ecrivent le texte francais : {{ t("Tableau de bord") }}. Les
dictionnaires ci-dessous donnent la traduction ; un texte absent reste en
francais (aucune page ne peut "casser" faute de traduction).
La langue est choisie par l'utilisateur (cookie `lang`).
"""
from __future__ import annotations

import json

from jinja2 import pass_context

LANGUAGES = {"fr": ("Francais", "ltr"), "ar": ("العربية", "rtl"), "en": ("English", "ltr")}

AR = {
    "Tableau de bord": "لوحة القيادة", "Importer": "استيراد", "Numériser / importer": "رقمنة / استيراد",
    "Documents": "الوثائق", "Échéancier": "جدول الاستحقاقات", "Tiers": "المتعاملون",
    "Comptabilité": "المحاسبة", "Journal d'audit": "سجل التدقيق", "Paramètres": "الإعدادات", "Déconnexion": "تسجيل الخروج",
    "Catégories": "الأصناف", "Espace isolé": "فضاء معزول", "Rechercher": "بحث", "Administrateur": "مسؤول",
    "Utilisateur": "مستخدم", "Connexion": "تسجيل الدخول", "Se connecter": "دخول",
    "Clé API du tenant": "مفتاح واجهة المؤسسة", "Compte de la plateforme": "حساب المنصة", "Mot de passe": "كلمة المرور",
    "E-mail": "البريد الإلكتروني", "Administration de la plateforme": "إدارة المنصة",
    "Facture": "فاتورة", "Devis / Facture proforma": "عرض سعر / فاتورة شكلية", "Bon de commande": "وصل طلب",
    "Bon de livraison": "وصل تسليم", "Contrat": "عقد", "Bulletin de paie": "كشف الراتب", "Relevé bancaire": "كشف حساب بنكي",
    "Document administratif": "وثيقة إدارية", "Autre document": "وثيقة أخرى",
    "En traitement": "قيد المعالجة", "À valider": "للمصادقة", "Archivé": "مؤرشف", "Erreur": "خطأ",
    "Archivés": "المؤرشفة", "En erreur": "بها أخطاء", "Total TTC des factures": "مجموع الفواتير بالرسوم",
    "Derniers documents": "آخر الوثائق", "Tout voir": "عرض الكل", "Répartition par catégorie": "التوزيع حسب الصنف",
    "Contrats à échéance": "عقود قريبة الانتهاء", "Activité récente": "النشاط الأخير", "Factures à payer": "فواتير للدفع",
    "Glissez-déposez vos fichiers ici": "اسحب ملفاتك وأفلتها هنا", "ou": "أو", "Parcourir": "تصفح",
    "Prendre une photo": "التقاط صورة", "Valider et archiver": "صادق وأرشف", "Relancer l'OCR": "إعادة التعرف الضوئي",
    "Télécharger": "تحميل", "Intégrité": "السلامة", "Supprimer": "حذف", "Enregistrer": "حفظ", "Annuler": "إلغاء",
    "Métadonnées": "البيانات الوصفية", "Conformité": "المطابقة", "Texte OCR": "النص المستخرج", "Historique": "السجل",
    "Lignes de la facture": "بنود الفاتورة", "Désignation": "التعيين", "Quantité": "الكمية",
    "Prix unitaire": "سعر الوحدة", "Montant": "المبلغ", "Classification": "التصنيف", "Confiance": "الثقة",
    "Commentaires": "التعليقات", "Partager": "مشاركة", "Étiquettes": "الوسوم", "Nouvelle version": "نسخة جديدة",
    "Circuit d'approbation": "مسار المصادقة", "Paiement": "الدفع", "Payée": "مدفوعة", "En attente": "في الانتظار",
    "En retard": "متأخرة", "Approuver": "موافقة", "Rejeter": "رفض", "Bon à payer": "صالح للدفع",
    "Marquer payée": "تأشير كمدفوعة", "Conservation": "الحفظ", "Gel juridique": "تجميد قانوني",
    "Fournisseurs": "الموردون", "Clients": "الزبائن", "Exporter": "تصدير", "Période": "الفترة",
    "TVA collectée": "الرسم المحصل", "TVA déductible": "الرسم القابل للخصم", "TVA à payer": "الرسم الواجب دفعه",
    "Aucun document.": "لا توجد وثائق.", "Sélection": "التحديد", "Langue": "اللغة", "Thème": "المظهر",
    "Sombre": "داكن", "Clair": "فاتح", "Bonjour": "مرحبا", "Achats": "المشتريات", "Ventes": "المبيعات",
    "Résultats": "النتائج", "Critères avancés": "معايير متقدمة", "Réinitialiser": "إعادة تعيين",
    "Vouliez-vous dire": "هل تقصد", "Interprétation": "التفسير", "Date": "التاريخ", "Statut": "الحالة",
    "Catégorie": "الصنف", "Référence": "المرجع", "Document": "الوثيقة", "Échéance": "تاريخ الاستحقاق",
    "Raccourcis clavier": "اختصارات لوحة المفاتيح", "Fermer": "إغلاق", "Entreprises": "المؤسسات",
    "Supervision de l'agent": "مراقبة الوكيل", "Composants": "المكونات", "Profil de l'entreprise": "ملف المؤسسة",
}

EN = {
    "Tableau de bord": "Dashboard", "Importer": "Import", "Numériser / importer": "Scan / import", "Documents": "Documents",
    "Échéancier": "Due dates", "Tiers": "Counterparties", "Comptabilité": "Accounting",
    "Journal d'audit": "Audit log", "Paramètres": "Settings", "Déconnexion": "Sign out", "Catégories": "Categories",
    "Espace isolé": "Isolated space", "Rechercher": "Search", "Administrateur": "Administrator", "Utilisateur": "User",
    "Connexion": "Sign in", "Se connecter": "Sign in", "Clé API du tenant": "Tenant API key",
    "Compte de la plateforme": "Platform account", "Mot de passe": "Password", "E-mail": "Email",
    "Administration de la plateforme": "Platform administration", "Facture": "Invoice",
    "Devis / Facture proforma": "Quote / pro forma", "Bon de commande": "Purchase order", "Bon de livraison": "Delivery note",
    "Contrat": "Contract", "Bulletin de paie": "Payslip", "Relevé bancaire": "Bank statement",
    "Document administratif": "Administrative document", "Autre document": "Other document",
    "En traitement": "Processing", "À valider": "To review", "Archivé": "Archived", "Erreur": "Error",
    "Archivés": "Archived", "En erreur": "Errors", "Total TTC des factures": "Invoices total (incl. tax)",
    "Derniers documents": "Latest documents", "Tout voir": "See all", "Répartition par catégorie": "By category",
    "Contrats à échéance": "Expiring contracts", "Activité récente": "Recent activity", "Factures à payer": "Invoices to pay",
    "Glissez-déposez vos fichiers ici": "Drag and drop your files here", "ou": "or", "Parcourir": "Browse",
    "Prendre une photo": "Take a photo", "Valider et archiver": "Approve and archive", "Relancer l'OCR": "Re-run OCR",
    "Télécharger": "Download", "Intégrité": "Integrity", "Supprimer": "Delete", "Enregistrer": "Save", "Annuler": "Cancel",
    "Métadonnées": "Metadata", "Conformité": "Compliance", "Texte OCR": "OCR text", "Historique": "History",
    "Lignes de la facture": "Invoice lines", "Désignation": "Description", "Quantité": "Qty",
    "Prix unitaire": "Unit price", "Montant": "Amount", "Classification": "Classification", "Confiance": "Confidence",
    "Commentaires": "Comments", "Partager": "Share", "Étiquettes": "Tags", "Nouvelle version": "New version",
    "Circuit d'approbation": "Approval workflow", "Paiement": "Payment", "Payée": "Paid", "En attente": "Pending",
    "En retard": "Overdue", "Approuver": "Approve", "Rejeter": "Reject", "Bon à payer": "Ready to pay",
    "Marquer payée": "Mark as paid", "Conservation": "Retention", "Gel juridique": "Legal hold",
    "Fournisseurs": "Suppliers", "Clients": "Customers", "Exporter": "Export", "Période": "Period",
    "TVA collectée": "Output VAT", "TVA déductible": "Input VAT", "TVA à payer": "VAT due", "Aucun document.": "No documents.",
    "Sélection": "Selection", "Langue": "Language", "Thème": "Theme", "Sombre": "Dark", "Clair": "Light",
    "Bonjour": "Hello", "Achats": "Purchases", "Ventes": "Sales", "Résultats": "Results",
    "Critères avancés": "Advanced filters", "Réinitialiser": "Reset", "Vouliez-vous dire": "Did you mean",
    "Interprétation": "Understood as", "Date": "Date", "Statut": "Status", "Catégorie": "Category",
    "Référence": "Reference", "Document": "Document", "Échéance": "Due date", "Raccourcis clavier": "Keyboard shortcuts",
    "Fermer": "Close", "Entreprises": "Companies", "Supervision de l'agent": "Agent monitoring", "Composants": "Components",
    "Profil de l'entreprise": "Company profile",
}

from .i18n_extra import AR_EXTRA, EN_EXTRA  # noqa: E402
from .services.tenant_config import NIF_FORMAT_ERROR  # noqa: E402

DESCRIPTIONS = [  # descriptions des parametres (services/tenant_config.py)
    ("Raison sociale de votre entreprise (distingue les factures d'achat et de vente)",
     "التسمية الاجتماعية لمؤسستك (تميز فواتير الشراء عن البيع)", "Your company name (distinguishes purchase and sales invoices)"),
    ("NIF de votre entreprise (15 ou 20 chiffres, facultatif)",
     "رقم التعريف الجبائي لمؤسستك (15 أو 20 رقمًا، اختياري)", "Your company tax ID (15 or 20 digits, optional)"),
    (NIF_FORMAT_ERROR, "أدخل رقم تعريف جبائي من 15 أو 20 رقمًا، أو اترك الحقل فارغًا.",
     "Enter a tax ID with 15 or 20 digits, or leave the field blank."),
    ("Langues Tesseract separees par '+' (fra = francais, ara = arabe, eng = anglais)",
     "لغات Tesseract مفصولة بـ '+' (fra فرنسية، ara عربية، eng إنجليزية)", "Tesseract languages separated by '+' (fra = French, ara = Arabic, eng = English)"),
    ("Confiance minimale de classification pour un archivage automatique (0 a 1)", "أدنى ثقة تصنيف للأرشفة التلقائية (من 0 إلى 1)", "Minimum classification confidence for automatic archiving (0 to 1)"),
    ("Archiver sans validation humaine quand la confiance est suffisante", "الأرشفة دون مصادقة بشرية عندما تكون الثقة كافية", "Archive without human review when confidence is sufficient"),
    ("Soumettre les factures d'achat a un circuit d'approbation avant paiement", "إخضاع فواتير الشراء لمسار مصادقة قبل الدفع", "Send purchase invoices through an approval workflow before payment"),
    ("Envoyer les alertes au tableau de bord du noyau", "إرسال التنبيهات إلى لوحة قيادة النواة", "Send alerts to the core dashboard"),
    ("Alerter quand un contrat expire dans moins de N jours", "التنبيه عندما ينتهي عقد في أقل من N يومًا", "Alert when a contract expires in less than N days"),
    ("Alerter N jours avant l'echeance de paiement d'une facture", "التنبيه N يومًا قبل استحقاق دفع فاتورة", "Alert N days before an invoice payment is due"),
    ("Adresses e-mail recevant le resume quotidien (separees par des virgules)", "عناوين البريد التي تستقبل الملخص اليومي (مفصولة بفواصل)", "Email addresses receiving the daily summary (comma-separated)"),
    ("Duree de conservation des pieces comptables, contrats et bulletins de paie (annees)", "مدة حفظ الوثائق المحاسبية والعقود وكشوف الرواتب (سنوات)", "Retention of accounting records, contracts and payslips (years)"),
    ("Duree de conservation des autres documents (annees)", "مدة حفظ الوثائق الأخرى (سنوات)", "Retention of other documents (years)"),
    ("Duree maximale de validite d'un lien de partage", "المدة القصوى لصلاحية رابط المشاركة", "Maximum validity of a share link"),
    ("Importer automatiquement les fichiers deposes dans le dossier « _A_traiter »", "استيراد الملفات الموضوعة في مجلد « _A_traiter » تلقائيًا", "Automatically import files dropped in the “_A_traiter” folder"),
    ("Importer les pieces jointes recues sur une boite e-mail (IMAP)", "استيراد المرفقات المستلمة على بريد إلكتروني (IMAP)", "Import attachments received in a mailbox (IMAP)"),
    ("Serveur IMAP (ex. imap.entreprise.dz)", "خادم IMAP (مثال imap.entreprise.dz)", "IMAP server (e.g. imap.company.dz)"),
    ("Port IMAP (993 = SSL)", "منفذ IMAP (993 = SSL)", "IMAP port (993 = SSL)"), ("Identifiant de la boite e-mail", "معرف البريد الإلكتروني", "Mailbox login"),
    ("Dossier a surveiller", "المجلد المراقب", "Folder to watch"), ("Mot de passe (stocke chiffre, jamais affiche)", "كلمة المرور (مخزنة مشفرة ولا تُعرض أبدًا)", "Password (stored encrypted, never displayed)"),
]
AR.update({**AR_EXTRA, **{fr: ar for fr, ar, _ in DESCRIPTIONS}, **dict(AR)})
EN.update({**EN_EXTRA, **{fr: en for fr, _, en in DESCRIPTIONS}, **dict(EN)})
DICTIONARIES = {"ar": AR, "en": EN}

# Textes utilises par le JavaScript (fenetres, notifications)
JS_KEYS = [
    NIF_FORMAT_ERROR,
    "Enregistré", "Erreur", "Document archivé", "Confirmer", "Annuler", "Supprimer ce document ? Cette action est définitive.",
    "Archiver ce document ? Le fichier deviendra non modifiable.", "Aucune modification à enregistrer", "Modifications en attente",
    "Lien copié", "Texte copié", "Traitement terminé", "En traitement", "À valider", "Archivé", "Refusé",
    "Valider →", "Voir le document existant", "Termine", "en cours", "Sélectionnez au moins un document",
]
AR.update({"Enregistré": "تم الحفظ", "Document archivé": "تمت الأرشفة", "Confirmer": "تأكيد", "Lien copié": "تم نسخ الرابط",
           "Texte copié": "تم نسخ النص", "Traitement terminé": "اكتملت المعالجة", "Refusé": "مرفوض"})
EN.update({"Enregistré": "Saved", "Document archivé": "Document archived", "Confirmer": "Confirm", "Lien copié": "Link copied",
           "Texte copié": "Text copied", "Traitement terminé": "Processing complete", "Refusé": "Rejected"})


def resolve_lang(value: str | None) -> str:
    return value if value in LANGUAGES else "fr"


def translate(lang: str, text: str) -> str:
    return DICTIONARIES.get(lang, {}).get(text, text)


@pass_context
def _t(context, text: str) -> str:
    return translate(context.get("lang", "fr"), text)


def js_messages(lang: str) -> str:
    return json.dumps({k: translate(lang, k) for k in JS_KEYS}, ensure_ascii=False)


def install(templates) -> None:
    templates.env.globals.update(t=_t, LANGUAGES=LANGUAGES, js_messages=js_messages)
