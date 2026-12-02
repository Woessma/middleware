import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from builders.ch_core_organization_builder import build_ch_core_organization
from converter.profile_detector import detect_profile
from mappers.organization_mapper import organization_to_fhir_params
from parser.cda.encounter_parser import parse_encounters
from parser.cda.organization_parser import parse_organization
from services import cda_bundle_service
from services.fhir_duplicate_service import FhirResourceMatchConflictError
from services.cda_technical_identity import (
    CDA_TECHNICAL_EPIC_IDENTIFIER_SYSTEMS,
    CDA_TECHNICAL_SOURCE_SYSTEM,
    cda_technical_source_identifier,
)


class CdaVariantImportTests(unittest.TestCase):
    def setUp(self):
        self.epic_path = Path(__file__).parent / "data" / "CDA-EPIC.xml"
        self.at_path = Path(__file__).parent / "data" / "CDA-AT.xml"

    def _bundle_lookup_response(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"entry": []}
        return response

    def test_detect_profile_recognizes_epic_and_austrian_documents(self):
        epic_profile = detect_profile(ET.parse(self.epic_path).getroot())
        at_profile = detect_profile(ET.parse(self.at_path).getroot())

        self.assertEqual(epic_profile["vendor"], "EPIC")
        self.assertEqual(epic_profile["profile"], "CCDA")
        self.assertEqual(at_profile["vendor"], "HL7-AT")
        self.assertEqual(at_profile["profile"], "ARZTBRIEF")

    def test_cda_to_fhir_bundle_builds_bundle_for_both_documents(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            epic_bundle = cda_bundle_service.cda_to_fhir_bundle(self.epic_path.read_bytes())
            at_bundle = cda_bundle_service.cda_to_fhir_bundle(self.at_path.read_bytes())

        self.assertEqual(epic_bundle["resourceType"], "Bundle")
        self.assertEqual(at_bundle["resourceType"], "Bundle")
        self.assertGreaterEqual(len(epic_bundle.get("entry", [])), 1)
        self.assertGreaterEqual(len(at_bundle.get("entry", [])), 1)

    def test_mdm_preparation_skips_existing_resource_lookups(self):
        with patch(
            "fhir.bundle.requests.get",
            side_effect=AssertionError("pre-MDM FHIR lookup was attempted"),
        ):
            bundle = cda_bundle_service.cda_to_fhir_bundle(
                self.epic_path.read_bytes(),
                resolve_existing=False,
            )

        self.assertEqual(bundle["resourceType"], "Bundle")
        self.assertTrue(bundle.get("entry"))

    def test_import_identity_is_stable_when_mdm_promotes_the_cda_entities(self):
        source = self.epic_path.read_bytes()
        options = {"resolve_existing": False, "prepare_import": True}

        with patch.object(cda_bundle_service, "_resolve_cda_import_entity", return_value=None):
            first = cda_bundle_service.cda_to_fhir_bundle(source, **options)
            repeated = cda_bundle_service.cda_to_fhir_bundle(source, **options)

        master_types = {"Patient", "Practitioner", "Organization"}
        with patch.object(
            cda_bundle_service, "_resolve_cda_import_entity",
            side_effect=lambda r: f"golden-{r['resourceType'].lower()}",
        ):
            canonical = cda_bundle_service.cda_to_fhir_bundle(source, **options)

        def identifiers(bundle):
            return [
                (r["resourceType"], r["identifier"])
                for e in bundle["entry"] if (r := e["resource"])["resourceType"] not in master_types
            ]

        def master_targets(bundle):
            return [
                e["request"]["url"]
                for e in bundle["entry"] if e["resource"]["resourceType"] in master_types
            ]

        self.assertEqual(len(master_targets(first)), 3)
        self.assertEqual(master_targets(repeated), master_targets(first))
        self.assertEqual(master_targets(canonical), [])
        self.assertEqual(identifiers(first), identifiers(repeated))
        self.assertEqual(identifiers(first), identifiers(canonical))
        role = next(e["resource"] for e in canonical["entry"] if e["resource"]["resourceType"] == "PractitionerRole")
        self.assertEqual(role["practitioner"]["reference"], "Practitioner/golden-practitioner")
        self.assertEqual(role["organization"]["reference"], "Organization/golden-organization")
        procedure = next(e["resource"] for e in canonical["entry"] if e["resource"]["resourceType"] == "Procedure")
        self.assertEqual(procedure["subject"]["reference"], "Patient/golden-patient")

    def test_technical_source_marker_is_only_added_to_new_import_patient(self):
        source = self.epic_path.read_bytes()
        with patch.object(cda_bundle_service, "_resolve_cda_import_entity", return_value=None):
            prepared = cda_bundle_service.cda_to_fhir_bundle(
                source, resolve_existing=False, prepare_import=True,
            )
            converted = cda_bundle_service.cda_to_fhir_bundle(
                source, resolve_existing=False,
            )

        prepared_patient = next(
            entry["resource"] for entry in prepared["entry"]
            if entry["resource"]["resourceType"] == "Patient"
        )
        converted_patient = next(
            entry["resource"] for entry in converted["entry"]
            if entry["resource"]["resourceType"] == "Patient"
        )
        expected_marker = cda_technical_source_identifier(
            prepared_patient, CDA_TECHNICAL_EPIC_IDENTIFIER_SYSTEMS
        )

        self.assertIn(expected_marker, prepared_patient["identifier"])
        self.assertFalse(any(
            identifier.get("system") == CDA_TECHNICAL_SOURCE_SYSTEM
            for identifier in converted_patient["identifier"]
        ))

    def test_cda_provider_fallback_only_uses_approved_identifier_and_blocks_ambiguity(self):
        system = cda_bundle_service.CDA_PROVIDER_IDENTIFIER_SYSTEMS["Practitioner"]
        approved = {"system": system, "value": "provider"}
        resource = {"resourceType": "Practitioner", "identifier": [
            {"system": "urn:oid:1.2.3", "value": "unapproved"}, approved,
        ]}
        with (
            patch.object(cda_bundle_service, "resolve_mdm_clinical_match", return_value=None),
            patch.object(cda_bundle_service, "feed_mdm_demographics", return_value=None),
            patch.object(cda_bundle_service, "find_existing_resource_by_identifier") as lookup,
        ):
            lookup.return_value = {"id": "source-123", "identifier": [approved]}
            self.assertEqual(cda_bundle_service._resolve_cda_import_entity(resource), "source-123")
            lookup.assert_called_once_with({"resourceType": "Practitioner", "identifier": [approved]})

            lookup.reset_mock(side_effect=True)
            lookup.side_effect = FhirResourceMatchConflictError("ambiguous")
            with self.assertRaisesRegex(FhirResourceMatchConflictError, "multiple existing resources"):
                cda_bundle_service._resolve_cda_import_entity(resource)

            lookup.reset_mock()
            self.assertIsNone(cda_bundle_service._resolve_cda_import_entity({
                "resourceType": "Organization", "identifier": [approved],
            }))
            lookup.assert_not_called()

    def test_at_encounter_parser_uses_encompassing_encounter_fallback(self):
        root = ET.parse(self.at_path).getroot()

        encounters = parse_encounters(root)

        self.assertEqual(len(encounters), 1)
        self.assertEqual(encounters[0].encounter_id, "Az123456")
        self.assertEqual(encounters[0].encounter_class, "AMB")
        self.assertEqual(encounters[0].status, "finished")
        self.assertEqual(encounters[0].start, "20190730104600+0200")
        self.assertEqual(encounters[0].end, "20190730132000+0200")

    def test_at_organization_parser_builds_street_from_street_name_and_house_number(self):
        root = ET.parse(self.at_path).getroot()
        org_node = root.find(
            ".//hl7:custodian/hl7:assignedCustodian/hl7:representedCustodianOrganization",
            {"hl7": "urn:hl7-org:v3"},
        )

        org = parse_organization(org_node)

        self.assertIsNotNone(org)
        self.assertEqual(org.name, "Amadeus Spital")
        self.assertEqual(org.street, "Mozartgasse 1-7")
        self.assertEqual(org.postal_code, "5350")
        self.assertEqual(org.city, "St.Wolfgang")
        self.assertEqual(org.country, "AUT")

    def test_at_organization_uses_root_only_identifier_for_deduplication(self):
        root = ET.parse(self.at_path).getroot()
        org_node = root.find(
            ".//hl7:custodian/hl7:assignedCustodian/hl7:representedCustodianOrganization",
            {"hl7": "urn:hl7-org:v3"},
        )

        org = parse_organization(org_node)
        params = organization_to_fhir_params(org)
        resource = build_ch_core_organization(org)

        self.assertEqual(params["identifier_system"], "urn:oid:1.2.40.0.34.99.4613")
        self.assertEqual(params["identifier_value"], "1.2.40.0.34.99.4613")
        self.assertEqual(
            resource["identifier"],
            [
                {
                    "system": "urn:oid:1.2.40.0.34.99.4613",
                    "value": "1.2.40.0.34.99.4613",
                }
            ],
        )

    def test_at_bundle_contains_single_encounter_resource(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(self.at_path.read_bytes())

        encounter_entries = [
            entry for entry in bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "Encounter"
        ]

        self.assertEqual(len(encounter_entries), 1)
        self.assertEqual(
            encounter_entries[0]["resource"]["identifier"][0],
            {
                "system": "urn:oid:1.2.840.114350.1.13.521.3.7.3.698084.8",
                "value": "Az123456",
            },
        )

    def test_generated_bundles_keep_multiple_posts_per_resource_type(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            epic_bundle = cda_bundle_service.cda_to_fhir_bundle(self.epic_path.read_bytes())

        encounter_entries = [
            entry for entry in epic_bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "Encounter"
        ]

        self.assertEqual(len(encounter_entries), 6)

        self.assertTrue(
            all(
                entry.get("request", {}).get("method") in {"POST", "PUT"}
                for entry in encounter_entries
            )
        )

    def test_bundle_includes_patient_resource_with_extended_demographics(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            epic_bundle = cda_bundle_service.cda_to_fhir_bundle(self.epic_path.read_bytes())
            at_bundle = cda_bundle_service.cda_to_fhir_bundle(self.at_path.read_bytes())

        epic_patient_entries = [
            entry for entry in epic_bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "Patient"
        ]
        at_patient_entries = [
            entry for entry in at_bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "Patient"
        ]

        self.assertEqual(len(epic_patient_entries), 1)
        self.assertEqual(len(at_patient_entries), 1)

        epic_patient = epic_patient_entries[0]["resource"]
        at_patient = at_patient_entries[0]["resource"]

        self.assertIn(
            epic_patient_entries[0]["request"]["method"],
            {"POST", "PUT"},
        )
        self.assertIn(
            epic_patient_entries[0]["request"]["url"],
            {"Patient", "Patient/123"},
        )
        self.assertFalse(epic_patient["deceasedBoolean"])
        self.assertEqual(epic_patient["maritalStatus"]["coding"][0]["code"], "S")
        self.assertEqual(epic_patient["address"][0]["state"], "BE")

        self.assertIn(
            at_patient_entries[0]["request"]["method"],
            {"POST", "PUT"},
        )
        self.assertIn(
            at_patient_entries[0]["request"]["url"],
            {"Patient", "Patient/123"},
        )
        self.assertEqual(at_patient["maritalStatus"]["coding"][0]["code"], "M")
        self.assertEqual(at_patient["communication"][0]["language"]["coding"][0]["code"], "de")
        self.assertEqual(at_patient["contact"][0]["name"]["family"], "Sorgenvoll")

    def test_at_bundle_omits_invalid_patient_and_quantity_fields(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="1008"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(self.at_path.read_bytes())

        patient = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Patient"
        )
        self.assertEqual(len(patient["contact"]), 1)
        self.assertNotIn("telecom", patient["contact"][0])

        birth_place = next(
            extension["valueAddress"]
            for extension in patient.get("extension", [])
            if extension["url"] == "http://hl7.org/fhir/StructureDefinition/patient-birthPlace"
        )
        self.assertEqual(birth_place["city"], "Graz")
        self.assertNotIn("text", birth_place)

        observations_without_unit = [
            entry["resource"]["valueQuantity"]
            for entry in bundle["entry"]
            if entry.get("resource", {}).get("resourceType") == "Observation"
            and "valueQuantity" in entry["resource"]
            and not entry["resource"]["valueQuantity"].get("unit")
        ]
        self.assertEqual(len(observations_without_unit), 2)
        self.assertTrue(
            all(set(quantity) == {"value"} for quantity in observations_without_unit)
        )

        related_persons = [
            entry["resource"]
            for entry in bundle["entry"]
            if entry.get("resource", {}).get("resourceType") == "RelatedPerson"
        ]
        self.assertTrue(any(person.get("telecom") for person in related_persons))

    def test_at_bundle_includes_document_references_and_binary_entries_for_clinical_notes(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(self.at_path.read_bytes())

        document_reference_entries = [
            entry for entry in bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "DocumentReference"
        ]

        binary_entries = [
            entry for entry in bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "Binary"
        ]

        self.assertGreaterEqual(len(document_reference_entries), 1)
        self.assertGreaterEqual(len(binary_entries), 1)

        binary_full_urls = {
            entry["fullUrl"]
            for entry in binary_entries
        }

        attachment_urls = {
            content["attachment"]["url"]
            for entry in document_reference_entries
            for content in entry.get("resource", {}).get("content", [])
            if content.get("attachment", {}).get("url")
        }

        self.assertTrue(attachment_urls)
        self.assertTrue(
            attachment_urls.issubset(binary_full_urls)
        )

    def test_bundle_includes_practitioner_and_organization_entries(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(self.epic_path.read_bytes())

        resource_types = [
            entry.get("resource", {}).get("resourceType")
            for entry in bundle.get("entry", [])
        ]

        # Die Middleware schreibt beim Convert nicht mehr nach HAPI;
        # Practitioner und Organization werden erst beim Import ueber
        # das Bundle angelegt und muessen deshalb enthalten sein.
        self.assertIn("Practitioner", resource_types)
        self.assertIn("Organization", resource_types)

    def test_transaction_bundle_preserves_cda_type_with_ch_core_composition(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(self.at_path.read_bytes())

        composition_entries = [
            entry for entry in bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "Composition"
        ]

        self.assertEqual(len(composition_entries), 1)

        composition = composition_entries[0]["resource"]

        self.assertEqual(
            composition["meta"]["profile"][0],
            "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-composition",
        )
        self.assertEqual(
            composition["type"]["coding"][0]["code"],
            "34764-1",
        )
        self.assertEqual(composition["subject"]["reference"], "Patient/123")
        self.assertEqual(composition["author"][0]["reference"], "Practitioner/456")
        self.assertEqual(composition["custodian"]["reference"], "Organization/789")
        self.assertGreaterEqual(len(composition.get("section", [])), 1)
        self.assertTrue(
            any(section.get("entry") for section in composition["section"])
        )

        bundle_references = {
            (
                f"{entry['resource']['resourceType']}/"
                f"{entry['resource']['id']}"
            )
            for entry in bundle["entry"]
            if entry.get("resource", {}).get("resourceType")
        }
        section_references = {
            entry_reference["reference"]
            for section in composition["section"]
            for entry_reference in section.get("entry", [])
        }
        self.assertTrue(section_references)
        self.assertTrue(section_references.issubset(bundle_references))

        entries_by_reference = {
            (
                f"{entry['resource']['resourceType']}/"
                f"{entry['resource']['id']}"
            ): entry
            for entry in bundle["entry"]
            if entry.get("resource", {}).get("resourceType")
            and entry.get("resource", {}).get("id")
        }
        for reference in section_references:
            self.assertEqual(
                entries_by_reference[reference]["request"],
                {"method": "PUT", "url": reference},
            )

    def test_document_bundle_mode_returns_ch_core_document_bundle(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(
                self.at_path.read_bytes(),
                bundle_type="document",
            )

        self.assertEqual(bundle["resourceType"], "Bundle")
        self.assertEqual(bundle["type"], "document")
        self.assertEqual(
            bundle["meta"]["profile"][0],
            "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-document",
        )

        self.assertGreaterEqual(len(bundle.get("entry", [])), 1)
        self.assertEqual(
            bundle["entry"][0]["resource"]["resourceType"],
            "Composition",
        )
        self.assertTrue(
            all("request" not in entry for entry in bundle.get("entry", []))
        )

    def test_bundle_includes_related_person_resources_with_ch_core_profile(self):
        with patch("fhir.bundle.requests.get", return_value=self._bundle_lookup_response()), \
             patch.object(cda_bundle_service, "resolve_patient_id", return_value="123"), \
             patch.object(cda_bundle_service, "resolve_practitioner_id", return_value="456"), \
             patch.object(cda_bundle_service, "resolve_organization_id", return_value="789"):
            bundle = cda_bundle_service.cda_to_fhir_bundle(self.epic_path.read_bytes())

        related_person_entries = [
            entry for entry in bundle.get("entry", [])
            if entry.get("resource", {}).get("resourceType") == "RelatedPerson"
        ]

        self.assertGreaterEqual(len(related_person_entries), 1)

        profile = related_person_entries[0]["resource"]["meta"]["profile"][0]
        patient_reference = related_person_entries[0]["resource"]["patient"]["reference"]

        self.assertEqual(
            profile,
            "http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-relatedperson",
        )
        self.assertEqual(patient_reference, "Patient/123")
