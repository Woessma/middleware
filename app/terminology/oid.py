"""OID terminology definitions."""

from .ch_term import (
    CH_EHEALTH_CODESYSTEM_FORMAT,
    CH_EHEALTH_CODESYSTEM_LANGUAGE,
    CH_EHEALTH_CODESYSTEM_AGENT_ROLE,
    CH_EHEALTH_CODESYSTEM_EPR_DELETION_STATUS,
    CH_EHEALTH_CODESYSTEM_PURPOSE_OF_USE,
    CH_EHEALTH_CODESYSTEM_ROLE,
    CH_EHEALTH_CODESYSTEM_ATC,
    CH_EHEALTH_CODESYSTEM_HPD,
    CH_EHEALTH_CODESYSTEM_MEDREG,
    CH_EHEALTH_CODESYSTEM_NAREG,
)

OID = {
    "1.2.840.114350.1.13.521.3.1": "CH_CORE_ORGANIZATION",
    "1.2.840.114350.1.13.521.3.2": "CH_CORE_PATIENT",
    "1.2.840.114350.1.13.521.3.3": "CH_CORE_PRACTITIONER",
    # CH-Term / CH eHealth code systems from CH Term (R4) v3.4.0
    "2.16.756.5.30.1.127.3.10.10": "CH_EHEALTH_CODESYSTEM_FORMAT",
    "2.16.756.5.30.1.127.3.10.12": "CH_EHEALTH_CODESYSTEM_LANGUAGE",
    "2.16.756.5.30.1.127.3.10.14": "CH_EHEALTH_CODESYSTEM_AGENT_ROLE",
    "2.16.756.5.30.1.127.3.10.18": "CH_EHEALTH_CODESYSTEM_EPR_DELETION_STATUS",
    "2.16.756.5.30.1.127.3.10.5": "CH_EHEALTH_CODESYSTEM_PURPOSE_OF_USE",
    "2.16.756.5.30.1.127.3.10.6": "CH_EHEALTH_CODESYSTEM_ROLE",
    "2.16.756.5.30.1.127.3.10.7": "CH_EHEALTH_CODESYSTEM_ATC",
    "2.16.756.5.30.1.127.3.10.9": "CH_EHEALTH_CODESYSTEM_HPD",
    "2.16.756.5.30.1.127.3.5": "CH_EHEALTH_CODESYSTEM_MEDREG",
    "2.16.756.5.30.1.127.3.6": "CH_EHEALTH_CODESYSTEM_NAREG",
}

OID_TO_NAME = {
    "2.16.840.1.113883.6.1": "LOINC",
    "2.16.840.1.113883.6.96": "SNOMED CT",
    "2.16.840.1.113883.6.88": "RxNorm",
    "2.16.840.1.113883.12.292": "CVX",
    "2.16.840.1.113883.6.8": "UCUM",
    "2.16.840.1.113883.6.69": "NDC",
    "2.16.840.1.113883.6.12": "CPT",
    "2.16.840.1.113883.6.345": "MED-RT",
    "2.16.840.1.113883.4.9": "UNII",
    "2.16.840.1.113883.6.3": "ICD-10",
    "2.16.840.1.113883.6.90": "ICD-10-CM",
    "2.16.840.1.113883.6.103": "ICD-9-CM",
    "2.16.840.1.113883.6.4": "ICD-10-PCS",
    "2.16.840.1.113883.5.111": "v3-RoleCode",
    "2.16.840.1.113883.5.4": "v3-ActCode",
    "2.16.840.1.113883.5.90": "v3-ParticipationType",
    "2.16.840.1.113883.5.88": "v3-ParticipationFunction",
    "2.16.840.1.113883.5.41": "v3-EntityClass",
    "2.16.840.1.113883.5.104": "v3-EntityDeterminer",
    "2.16.840.1.113883.5.1008": "v3-NullFlavor",
    "2.16.840.1.113883.5.1": "v3-AdministrativeGender",
    "2.16.840.1.113883.5.2": "v3-MaritalStatus",
    "2.16.840.1.113883.4.873": "URI",
    "2.16.840.1.113883.6.121": "BCP 47",
    "2.16.840.1.113883.6.73": "ATC",
    "2.16.756.5.30.1.127.3.10.10": "CH eHealth CodeSystem Format",
    "2.16.756.5.30.1.127.3.10.12": "CH eHealth CodeSystem Language",
    "2.16.756.5.30.1.127.3.10.14": "CH eHealth CodeSystem Agent Role",
    "2.16.756.5.30.1.127.3.10.18": "CH eHealth CodeSystem EPR Deletion Status",
    "2.16.756.5.30.1.127.3.10.5": "CH eHealth CodeSystem Purpose of Use",
    "2.16.756.5.30.1.127.3.10.6": "CH eHealth CodeSystem Role",
    "2.16.756.5.30.1.127.3.10.7": "CH eHealth CodeSystem ATC",
    "2.16.756.5.30.1.127.3.10.9": "CH eHealth CodeSystem HPD",
    "2.16.756.5.30.1.127.3.5": "CH eHealth CodeSystem MedReg",
    "2.16.756.5.30.1.127.3.6": "CH eHealth CodeSystem NAREG",
}

OID_TO_FHIR_SYSTEM = {
    "2.16.840.1.113883.6.1": "http://loinc.org",
    "2.16.840.1.113883.6.96": "http://snomed.info/sct",
    "2.16.840.1.113883.6.69": "http://hl7.org/fhir/sid/ndc",
    "2.16.840.1.113883.12.292": "http://hl7.org/fhir/sid/cvx",
    "2.16.840.1.113883.6.88": "http://www.nlm.nih.gov/research/umls/rxnorm",
    "2.16.840.1.113883.6.12": "http://www.ama-assn.org/go/cpt",
    "2.16.840.1.113883.6.345": "http://va.gov/terminology/medrt",
    "2.16.840.1.113883.4.9": "http://fdasis.nlm.nih.gov",
    "2.16.840.1.113883.6.3": "http://hl7.org/fhir/sid/icd-10",
    "2.16.840.1.113883.6.90": "http://hl7.org/fhir/sid/icd-10-cm",
    "2.16.840.1.113883.6.103": "http://hl7.org/fhir/sid/icd-9-cm",
    "2.16.840.1.113883.6.4": "http://hl7.org/fhir/sid/icd-10-pcs",
    "2.16.840.1.113883.5.111": "http://terminology.hl7.org/CodeSystem/v3-RoleCode",
    "2.16.840.1.113883.5.4": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
    "2.16.840.1.113883.5.90": "http://terminology.hl7.org/CodeSystem/v3-ParticipationType",
    "2.16.840.1.113883.5.88": "http://terminology.hl7.org/CodeSystem/v3-ParticipationFunction",
    "2.16.840.1.113883.5.41": "http://terminology.hl7.org/CodeSystem/v3-EntityClass",
    "2.16.840.1.113883.5.104": "http://terminology.hl7.org/CodeSystem/v3-EntityDeterminer",
    "2.16.840.1.113883.5.1008": "http://terminology.hl7.org/CodeSystem/v3-NullFlavor",
    "2.16.840.1.113883.5.1": "http://terminology.hl7.org/CodeSystem/v3-AdministrativeGender",
    "2.16.840.1.113883.5.2": "http://terminology.hl7.org/CodeSystem/v3-MaritalStatus",
    "2.16.840.1.113883.4.873": "urn:ietf:rfc:3986",
    "2.16.840.1.113883.6.121": "urn:ietf:bcp:47",
    "2.16.840.1.113883.6.73": "http://www.whocc.no/atc",
    "2.16.756.5.30.1.127.3.10.10": CH_EHEALTH_CODESYSTEM_FORMAT,
    "2.16.756.5.30.1.127.3.10.12": CH_EHEALTH_CODESYSTEM_LANGUAGE,
    "2.16.756.5.30.1.127.3.10.14": CH_EHEALTH_CODESYSTEM_AGENT_ROLE,
    "2.16.756.5.30.1.127.3.10.18": CH_EHEALTH_CODESYSTEM_EPR_DELETION_STATUS,
    "2.16.756.5.30.1.127.3.10.5": CH_EHEALTH_CODESYSTEM_PURPOSE_OF_USE,
    "2.16.756.5.30.1.127.3.10.6": CH_EHEALTH_CODESYSTEM_ROLE,
    "2.16.756.5.30.1.127.3.10.7": CH_EHEALTH_CODESYSTEM_ATC,
    "2.16.756.5.30.1.127.3.10.9": CH_EHEALTH_CODESYSTEM_HPD,
    "2.16.756.5.30.1.127.3.5": CH_EHEALTH_CODESYSTEM_MEDREG,
    "2.16.756.5.30.1.127.3.6": CH_EHEALTH_CODESYSTEM_NAREG,
}

# Human-readable names for Patient.identifier system URIs.
IDENTIFIER_SYSTEM_TO_NAME = {}


def oid_to_fhir_system(oid):
    if not oid:
        return None
    return OID_TO_FHIR_SYSTEM.get(oid)
