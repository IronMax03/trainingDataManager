"""Patient registration and the clinical and personal projections of patient data."""

import os
from collections.abc import Callable
from datetime import date

from tdm.services.session import Problem, Session, one

# A new patient: the clinical part in `patient`, the personal part encrypted in `patient_identity`.
# One statement, so both rows are saved or neither. Names start with public. so that nobody's own
# function or table with the same name is used instead (it could catch the key).
ADD_PATIENT = """
WITH new_patient AS (
    INSERT INTO public.patient (sex) VALUES (%(sex)s) RETURNING patient_id
), identity AS (
    INSERT INTO public.patient_identity (patient_id, name_enc, address_enc, birth_date_enc, hospital_no_enc)
    SELECT patient_id,
           public.pgp_sym_encrypt(%(name)s, %(key)s),
           public.pgp_sym_encrypt(%(address)s, %(key)s),
           public.pgp_sym_encrypt(%(birth_date)s, %(key)s),
           public.pgp_sym_encrypt(%(hospital_no)s, %(key)s)
    FROM new_patient
)
SELECT patient_id FROM new_patient
"""

# What download saves about the patients: the clinical part for everyone, plus the personal part
# (decrypted with the key) for those PostgreSQL lets read patient_identity.
PATIENTS = "SELECT patient_id, sex, raw_file_path FROM public.patient ORDER BY patient_id"
PATIENTS_WITH_PERSONAL_DATA = """
SELECT p.patient_id, p.sex, p.raw_file_path,
       public.pgp_sym_decrypt(i.name_enc, %(key)s) AS name,
       public.pgp_sym_decrypt(i.address_enc, %(key)s) AS address,
       public.pgp_sym_decrypt(i.birth_date_enc, %(key)s) AS birth_date,
       public.pgp_sym_decrypt(i.hospital_no_enc, %(key)s) AS hospital_no
FROM public.patient p LEFT JOIN public.patient_identity i USING (patient_id)
ORDER BY p.patient_id
"""

KEY_MISSING = "Put the team's encryption key in .env as TDM_DATA_KEY (at least 16 characters, see README)."


def data_key() -> str:
    key = os.environ.get("TDM_DATA_KEY", "")
    if len(key) < 16:
        raise Problem(KEY_MISSING)
    return key


def register(session: Session, details: Callable[[], dict[str, str]]) -> int:
    session.require(
        "SELECT has_table_privilege('public.patient', 'INSERT') AND has_table_privilege('public.patient', 'SELECT')"
        " AND has_table_privilege('public.patient_identity', 'INSERT')",
        "Only admins and medical users can add patients.",
    )
    key = data_key()
    fields = details()  # the CLI should only prompt after the permission and key checks
    sex, name = fields["sex"].strip().upper(), fields["name"].strip()
    if sex not in ("F", "M", "U"):
        raise Problem("Sex must be F, M or U. Nothing was saved.")
    if not name:
        raise Problem("The name can't be empty. Nothing was saved.")
    birth_date = fields.get("birth_date", "").strip()
    if birth_date:
        try:
            born = date.fromisoformat(birth_date)
        except ValueError as error:
            raise Problem("Write the date of birth as YYYY-MM-DD, e.g. 2012-03-04. Nothing was saved.") from error
        if born > date.today():
            raise Problem("The date of birth is in the future. Nothing was saved.")
        birth_date = born.isoformat()
    values = {
        "sex": sex, "name": name, "key": key, "birth_date": birth_date or None,
        "address": fields.get("address", "").strip() or None,
        "hospital_no": fields.get("hospital_no", "").strip() or None,
    }
    return one(session.execute(ADD_PATIENT, values))[0]


def identity(session: Session, patient_id: int) -> tuple:
    """Only decrypt on explicit request, for the selected patient."""
    session.require("SELECT has_table_privilege('public.patient_identity','SELECT')",
                    "Only admins and medical users can view personal data.")
    row = session.conn.execute(
        "SELECT public.pgp_sym_decrypt(name_enc, %(key)s), public.pgp_sym_decrypt(address_enc, %(key)s),"
        " public.pgp_sym_decrypt(birth_date_enc, %(key)s), public.pgp_sym_decrypt(hospital_no_enc, %(key)s)"
        " FROM public.patient_identity WHERE patient_id = %(patient)s",
        {"key": data_key(), "patient": patient_id},
    ).fetchone()
    if row is None:
        raise Problem("No personal details were recorded for this patient.")
    return row
