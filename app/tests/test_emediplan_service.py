import base64
import gzip
import json
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import Mock, patch

from services.emediplan_service import (
    build_ch_emed_validation_bundle,
    enrich_emediplan_bundle,
    emediplan_to_fhir_bundle,
    fhir_medications_to_epic_cda,
    fetch_medication_bundle_from_fhir_server,
    import_emediplan_to_fhir_server,
    import_bundle_to_fhir_server,
    parse_emediplan_payload,
)


class EmediplanServiceTests(unittest.TestCase):
    def test_collection_full_urls_are_stable_and_all_local_references_resolve(self):
        source = self._sample_emediplan_object()
        source["Patient"]["Med"] = {
            "Meas": [{"Type": 1, "Unit": 2, "Val": "53"}],
            "Rc": [{"Id": 1, "R": [577]}],
        }
        raw = json.dumps(source).encode()
        first = emediplan_to_fhir_bundle(raw)
        second = emediplan_to_fhir_bundle(raw)
        self.assertEqual(first, second)
        urls = {entry["fullUrl"] for entry in first["entry"]}
        self.assertEqual(len(urls), len(first["entry"]))
        for entry in first["entry"]:
            self.assertTrue(entry["fullUrl"].startswith("urn:uuid:"))
            self.assertNotIn("request", entry)

        references = []

        def collect(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key == "reference":
                        references.append(item)
                    else:
                        collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        collect(first)
        self.assertTrue(references)
        self.assertTrue(all(reference in urls for reference in references))

    def _sample_emediplan_object(self):
        return {
            "Id": "plan-1",
            "Auth": "7601000000000",
            "Dt": "2026-07-29T09:15:00+02:00",
            "MedType": 1,
            "Patient": {
                "FName": "Max",
                "LName": "Muster",
                "BDt": "1980-01-01",
                "Gender": 1,
                "Street": "Musterweg 1",
                "Zip": "3000",
                "City": "Bern",
                "Phone": "+41580000000",
                "Ids": [
                    {
                        "Type": 1,
                        "Val": "756.1234.5678.97",
                    }
                ],
            },
            "Medicaments": [
                {
                    "Id": "7680123456789",
                    "IdType": 2,
                    "Unit": "STK",
                    "TkgRsn": "Hypertonie",
                    "AppInstr": "Nach dem Essen",
                    "Pos": [
                        {
                            "DtFrom": "2026-07-01",
                            "DtTo": "2026-12-31",
                            "D": [1, 0, 1, 0],
                        }
                    ],
                }
            ],
        }

    @patch("services.emediplan_service.lookup_gln")
    def test_convert_creates_ch_core_practitioner_with_gln_oid(self, mock_lookup):
        mock_lookup.return_value = None
        payload = self._sample_emediplan_object()
        payload["Medicaments"][0]["PrscbBy"] = "7601009545993"

        bundle = emediplan_to_fhir_bundle(json.dumps(payload).encode("utf-8"))

        practitioner = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Practitioner"
        )
        statement = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "MedicationStatement"
        )
        self.assertEqual(
            practitioner["meta"]["profile"],
            ["http://fhir.ch/ig/ch-core/StructureDefinition/ch-core-practitioner"],
        )
        self.assertEqual(
            practitioner["identifier"],
            [{"system": "urn:oid:2.51.1.3", "value": "7601009545993"}],
        )
        self.assertEqual(
            statement["informationSource"]["reference"],
            next(entry["fullUrl"] for entry in bundle["entry"] if entry["resource"] == practitioner),
        )

    def _sample_chmed16a_payload(self):
        obj = self._sample_emediplan_object()
        data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        compressed = gzip.compress(data)
        encoded = base64.b64encode(compressed).decode("ascii")
        return f"CHMED16A1{encoded}".encode("utf-8")

    def test_convert_chmed16a_payload_to_fhir_bundle(self):
        bundle = emediplan_to_fhir_bundle(self._sample_chmed16a_payload())

        self.assertEqual(bundle["resourceType"], "Bundle")
        self.assertEqual(bundle["type"], "collection")
        self.assertEqual(
            bundle["identifier"],
            {
                "system": "https://emediplan.ch/fhir/NamingSystem/emediplan-plan-id",
                "value": "plan-1",
            },
        )

        resources = [entry["resource"] for entry in bundle["entry"]]
        resource_types = [resource["resourceType"] for resource in resources]

        self.assertIn("Patient", resource_types)
        self.assertIn("Medication", resource_types)
        self.assertIn("MedicationStatement", resource_types)

        statement = next(
            resource
            for resource in resources
            if resource["resourceType"] == "MedicationStatement"
        )

        self.assertEqual(statement["status"], "active")
        self.assertIn("medicationReference", statement)
        # Plan-level Dt becomes dateAsserted (CH-EMED requirement, valid in CH-Core).
        self.assertEqual(statement["dateAsserted"], "2026-07-29T09:15:00+02:00")

        medication = next(
            resource
            for resource in resources
            if resource["resourceType"] == "Medication"
        )
        coding_systems = {
            coding["system"]: coding["code"]
            for coding in medication["code"]["coding"]
        }
        # GTINs carry both the CH-EMED slice system and the legacy sgtin coding.
        self.assertEqual(coding_systems["urn:oid:2.51.1.1"], "7680123456789")
        self.assertEqual(coding_systems["urn:epc:id:sgtin"], "7680123456789")

        # Every DomainResource carries a generated narrative (dom-6), like CDA->FHIR.
        for resource in resources:
            self.assertEqual(resource["text"]["status"], "generated")
            self.assertIn('xmlns="http://www.w3.org/1999/xhtml"', resource["text"]["div"])

    def test_invalid_plan_date_is_not_mapped_to_date_asserted(self):
        payload = self._sample_emediplan_object()
        payload["Dt"] = "29.07.2026 09:15"

        bundle = emediplan_to_fhir_bundle(json.dumps(payload).encode("utf-8"))

        statement = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "MedicationStatement"
        )
        self.assertNotIn("dateAsserted", statement)

    def test_build_ch_emed_validation_bundle_is_an_advisory_transform(self):
        payload = self._sample_emediplan_object()
        payload["Medicaments"][0]["PrscbBy"] = "Dr. med. Beispiel"
        bundle = emediplan_to_fhir_bundle(json.dumps(payload).encode("utf-8"))
        strict_profile = (
            "http://fhir.ch/ig/ch-emed/StructureDefinition/ch-emed-medicationstatement"
        )

        strict = build_ch_emed_validation_bundle(bundle)

        statements = [
            entry["resource"]
            for entry in strict["entry"]
            if entry["resource"]["resourceType"] == "MedicationStatement"
        ]
        self.assertTrue(statements)
        for statement in statements:
            self.assertIn(strict_profile, statement["meta"]["profile"])
            # Medication is embedded as contained resource with a #-reference.
            contained = statement["contained"][0]
            self.assertEqual(contained["resourceType"], "Medication")
            self.assertNotIn("text", contained)
            self.assertEqual(
                statement["medicationReference"]["reference"], f"#{contained['id']}"
            )
            # Identifier becomes a stable urn:uuid.
            identifier = statement["identifier"][0]
            self.assertEqual(identifier["system"], "urn:ietf:rfc:3986")
            self.assertTrue(identifier["value"].startswith("urn:uuid:"))
            # informationSource points to a PractitionerRole entry.
            source_reference = statement["informationSource"]["reference"]
            role = next(
                entry["resource"]
                for entry in strict["entry"]
                if entry["fullUrl"] == source_reference
            )
            self.assertEqual(role["resourceType"], "PractitionerRole")

        # Contained medications are removed as standalone entries.
        self.assertFalse(
            [
                entry
                for entry in strict["entry"]
                if entry["resource"]["resourceType"] == "Medication"
            ]
        )
        # Deterministic transform for identical input.
        self.assertEqual(strict, build_ch_emed_validation_bundle(bundle))

        # Convert/import output stays on CH-Core without contained resources.
        for entry in bundle["entry"]:
            resource = entry["resource"]
            if resource["resourceType"] == "MedicationStatement":
                self.assertNotIn("contained", resource)
                self.assertNotIn(strict_profile, resource["meta"]["profile"])

    def test_build_ch_emed_validation_bundle_ignores_non_bundles(self):
        self.assertEqual(
            build_ch_emed_validation_bundle({"resourceType": "Patient"}),
            {"resourceType": "Patient"},
        )

    @patch("services.emediplan_service.lookup_gln")
    def test_plan_author_gln_is_information_source_fallback(self, mock_lookup):
        mock_lookup.return_value = None
        payload = self._sample_emediplan_object()
        payload["Auth"] = "7601009545993"
        payload["Medicaments"][0].pop("PrscbBy", None)

        bundle = emediplan_to_fhir_bundle(json.dumps(payload).encode("utf-8"))

        statement = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "MedicationStatement"
        )
        practitioner = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Practitioner"
        )
        self.assertEqual(
            practitioner["identifier"],
            [{"system": "urn:oid:2.51.1.3", "value": "7601009545993"}],
        )
        self.assertIn("informationSource", statement)

    def test_parse_chmed16a_uncompressed_json_preserves_string_whitespace(self):
        source = b'CHMED16A0{"Rmk":"take  with  food"}'

        payload = parse_emediplan_payload(source)

        self.assertEqual(payload["Rmk"], "take  with  food")

    def test_parse_chmed16a_prefix_is_case_insensitive(self):
        payload = self._sample_chmed16a_payload().replace(
            b"CHMED16A1", b"chmed16a1", 1
        )

        parsed = parse_emediplan_payload(payload)

        self.assertEqual(parsed["Id"], "plan-1")

    def test_parse_chmed16a_rejects_unsupported_compression_and_invalid_data(self):
        for payload in (
            b"CHMED16A2{}",
            b"CHMED16A1not-base64",
            b"CHMED16A1bm90LWd6aXA=",
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_emediplan_payload(payload)

    def test_create_epic_cda_from_fhir_bundle(self):
        med_object_json = json.dumps(self._sample_emediplan_object()).encode("utf-8")
        bundle = emediplan_to_fhir_bundle(med_object_json)

        cda_xml = fhir_medications_to_epic_cda(bundle)

        self.assertTrue(cda_xml.startswith("<?xml"))

        ns = {"hl7": "urn:hl7-org:v3"}
        root = ET.fromstring(cda_xml)

        section_code = root.find(
            ".//hl7:section/hl7:code",
            ns,
        )

        self.assertIsNotNone(section_code)
        self.assertEqual(section_code.attrib.get("code"), "10160-0")

        entries = root.findall(
            ".//hl7:section/hl7:entry/hl7:substanceAdministration",
            ns,
        )
        self.assertEqual(len(entries), 1)

    @patch("services.emediplan_service.lookup_gln", return_value=None)
    def test_epic_cda_resolves_e_mediplan_bundle_full_urls(self, _lookup_gln):
        source = self._sample_emediplan_object()
        source["Medicaments"][0]["PrscbBy"] = "7601009545993"
        bundle = emediplan_to_fhir_bundle(json.dumps(source).encode("utf-8"))
        ns = {"hl7": "urn:hl7-org:v3"}

        root = ET.fromstring(fhir_medications_to_epic_cda(bundle))

        medication = next(
            entry["resource"] for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Medication"
        )
        code = root.find(".//hl7:manufacturedMaterial/hl7:code", ns)
        self.assertEqual(code.get("code"), medication["code"]["coding"][0]["code"])
        self.assertNotIn("Unknown medication", "".join(root.itertext()))
        author_id = root.find(".//hl7:substanceAdministration/hl7:author/hl7:assignedAuthor/hl7:id", ns)
        self.assertEqual(author_id.get("extension"), "7601009545993")

    def test_epic_cda_includes_e_mediplan_measurements_and_risks(self):
        source = self._sample_emediplan_object()
        source["Patient"]["Med"] = {
            "Meas": [{"Type": 1, "Unit": 2, "Val": "53"}],
            "Rc": [{"Id": 1, "R": [577]}, {"Id": 6, "R": [555]}],
        }
        bundle = emediplan_to_fhir_bundle(json.dumps(source).encode("utf-8"))
        ns = {"hl7": "urn:hl7-org:v3"}
        root = ET.fromstring(fhir_medications_to_epic_cda(bundle))
        sections = {
            section.findtext("hl7:title", namespaces=ns): [
                item.text for item in section.findall("hl7:text/hl7:list/hl7:item", ns)
            ]
            for section in root.findall(".//hl7:section", ns)
        }
        self.assertEqual(sections["Messwerte"], ["Body weight: 53.0 kg"])
        self.assertEqual(sections["eMediplan-Risikoangaben"], [
            "Renal insufficiency: Renal insufficiency, mild (Clcr >=60-89 ml/min)",
            "Allergies: Allergy to penicillins",
        ])

        observation = next(
            entry["resource"] for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Observation"
        )
        observation["subject"]["reference"] = "Patient/another"
        root = ET.fromstring(fhir_medications_to_epic_cda(bundle))
        self.assertNotIn("Messwerte", [
            section.findtext("hl7:title", namespaces=ns)
            for section in root.findall(".//hl7:section", ns)
        ])

    def test_epic_cda_rejects_incomplete_emediplan_measurements(self):
        source = self._sample_emediplan_object()
        source["Patient"]["Med"] = {"Meas": [{"Type": 1, "Unit": 2, "Val": "53"}]}
        bundle = emediplan_to_fhir_bundle(json.dumps(source).encode("utf-8"))
        observation = next(
            entry["resource"] for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Observation"
        )
        observation["valueQuantity"].pop("value")
        with self.assertRaisesRegex(ValueError, "measurement requires"):
            fhir_medications_to_epic_cda(bundle)

    def test_epic_cda_includes_extended_patient_role_demographics(self):
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Patient",
                        "id": "p1",
                        "identifier": [
                            {
                                "system": "urn:oid:2.16.756.5.32",
                                "value": "7560528012402",
                            }
                        ],
                        "name": [
                            {
                                "family": "Matter",
                                "given": ["Maxima"],
                            }
                        ],
                        "birthDate": "1981-01-12",
                        "gender": "female",
                        "address": [
                            {
                                "line": ["Testhausenstrasse 5"],
                                "postalCode": "3000",
                                "city": "Bern",
                                "state": "BE",
                                "country": "CHE",
                            }
                        ],
                        "telecom": [
                            {
                                "system": "phone",
                                "value": "+41769999999999",
                                "use": "mobile",
                            },
                            {
                                "system": "email",
                                "value": "maxima.matter@example.org",
                            },
                        ],
                    }
                },
                {
                    "resource": {
                        "resourceType": "Medication",
                        "id": "m1",
                        "code": {
                            "text": "Test Med",
                        },
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationStatement",
                        "id": "ms1",
                        "status": "active",
                        "subject": {"reference": "Patient/p1"},
                        "medicationReference": {"reference": "Medication/m1"},
                    }
                },
            ],
        }

        cda_xml = fhir_medications_to_epic_cda(bundle)

        ns = {
            "hl7": "urn:hl7-org:v3",
        }
        root = ET.fromstring(cda_xml)

        patient_role = root.find(".//hl7:recordTarget/hl7:patientRole", ns)
        self.assertIsNotNone(patient_role)

        patient_id = root.find(
            ".//hl7:recordTarget/hl7:patientRole/hl7:id",
            ns,
        )
        self.assertIsNotNone(patient_id)
        self.assertEqual(patient_id.attrib.get("root"), "urn:oid:2.16.756.5.32")
        self.assertEqual(patient_id.attrib.get("extension"), "7560528012402")

        street = root.find(
            ".//hl7:recordTarget/hl7:patientRole/hl7:addr/hl7:streetAddressLine",
            ns,
        )
        self.assertIsNotNone(street)
        self.assertEqual(street.text, "Testhausenstrasse 5")

        telecom_values = {
            item.attrib.get("value")
            for item in root.findall(
                ".//hl7:recordTarget/hl7:patientRole/hl7:telecom",
                ns,
            )
        }
        self.assertIn("tel:+41769999999999", telecom_values)
        self.assertIn("mailto:maxima.matter@example.org", telecom_values)

    def test_epic_cda_contains_code_translations_for_multiple_codings(self):
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Patient",
                        "id": "p1",
                        "name": [{"family": "Muster", "given": ["Max"]}],
                        "birthDate": "1980-01-01",
                    }
                },
                {
                    "resource": {
                        "resourceType": "Medication",
                        "id": "m1",
                        "code": {
                            "coding": [
                                {
                                    "system": "urn:epc:id:sgtin",
                                    "code": "7680485780715",
                                    "display": "Torem 10, Tabletten",
                                },
                                {
                                    "system": "https://emediplan.ch/fhir/NamingSystem/pharmacode",
                                    "code": "1551274",
                                    "display": "1551274",
                                },
                                {
                                    "system": "urn:oid:2.51.1.1",
                                    "code": "7680485780715",
                                    "display": "Torem 10, Tabletten",
                                },
                                {
                                    "system": "http://snomed.info/sct",
                                    "code": "27658006",
                                    "display": "Amoxicillin (substance)",
                                },
                            ],
                            "text": "Torem 10, Tabletten",
                        },
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationStatement",
                        "id": "ms1",
                        "status": "active",
                        "subject": {"reference": "Patient/p1"},
                        "medicationReference": {"reference": "Medication/m1"},
                    }
                },
            ],
        }

        cda_xml = fhir_medications_to_epic_cda(bundle)
        ns = {"hl7": "urn:hl7-org:v3"}
        root = ET.fromstring(cda_xml)

        code_node = root.find(
            ".//hl7:manufacturedMaterial/hl7:code",
            ns,
        )

        self.assertIsNotNone(code_node)
        self.assertEqual(code_node.attrib.get("code"), "7680485780715")
        self.assertEqual(code_node.attrib.get("codeSystem"), "2.51.1.1")

        translations = root.findall(
            ".//hl7:manufacturedMaterial/hl7:code/hl7:translation",
            ns,
        )

        self.assertEqual(len(translations), 1)

        translation_pairs = {
            (item.attrib.get("codeSystem"), item.attrib.get("code"))
            for item in translations
        }

        self.assertIn(
            (
                "2.16.840.1.113883.6.96",
                "27658006",
            ),
            translation_pairs,
        )
        narrative = "".join(root.itertext())
        self.assertIn("urn:epc:id:sgtin: 7680485780715", narrative)
        self.assertIn("https://emediplan.ch/fhir/NamingSystem/pharmacode: 1551274", narrative)
        self.assertEqual(code_node.find("hl7:originalText/hl7:reference", ns).get("value"), "#med1")

    def test_epic_cda_preserves_invalid_code_system_and_text_only_route(self):
        bundle = emediplan_to_fhir_bundle(json.dumps(self._sample_emediplan_object()).encode())
        medication = next(
            entry["resource"] for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Medication"
        )
        medication["code"] = {"coding": [{"system": "urn:oid:1.40.1", "code": "local"}]}
        statement = next(
            entry["resource"] for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "MedicationStatement"
        )
        statement["dosage"][0]["route"] = {"coding": [{"display": "Local route"}]}
        root = ET.fromstring(fhir_medications_to_epic_cda(bundle))
        ns = {"hl7": "urn:hl7-org:v3"}
        code = root.find(".//hl7:manufacturedMaterial/hl7:code", ns)
        self.assertEqual(code.get("nullFlavor"), "UNK")
        self.assertIsNone(code.get("codeSystem"))
        self.assertIn("urn:oid:1.40.1: local", "".join(root.itertext()))
        self.assertIn("Einnahmeweg: Local route", "".join(root.itertext()))
        self.assertIsNone(root.find(".//hl7:substanceAdministration/hl7:routeCode", ns))

    def test_epic_cda_includes_medication_list_items(self):
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Patient",
                        "id": "p1",
                        "name": [{"family": "Muster", "given": ["Max"]}],
                    }
                },
                {
                    "resource": {
                        "resourceType": "Medication",
                        "id": "m1",
                        "code": {"text": "ROACCUTAN Weichkaps 10 mg"},
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationStatement",
                        "id": "ms1",
                        "status": "active",
                        "subject": {"reference": "Patient/p1"},
                        "medicationReference": {"reference": "Medication/m1"},
                    }
                },
            ],
        }

        cda_xml = fhir_medications_to_epic_cda(bundle)
        ns = {"hl7": "urn:hl7-org:v3"}
        root = ET.fromstring(cda_xml)

        item = root.find(".//hl7:section/hl7:text/hl7:list/hl7:item", ns)
        self.assertIsNotNone(item)
        self.assertIn("ROACCUTAN Weichkaps 10 mg", item.text)

        code_node = root.find(".//hl7:manufacturedMaterial/hl7:code", ns)
        self.assertIsNotNone(code_node)
        self.assertEqual(code_node.attrib.get("displayName"), "ROACCUTAN Weichkaps 10 mg")

    def test_epic_cda_maps_effective_datetime_dose_route_and_filtered_notes(self):
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Patient",
                        "id": "p1",
                        "name": [{"family": "Muster", "given": ["Max"]}],
                    }
                },
                {
                    "resource": {
                        "resourceType": "Medication",
                        "id": "m1",
                        "identifier": [
                            {
                                "system": "urn:epc:id:sgtin",
                                "value": "7680485780715",
                            }
                        ],
                        "code": {
                            "text": "Ramipril (TRIATEC) 1.25 mg Tablette",
                        },
                    }
                },
                {
                    "resource": {
                        "resourceType": "MedicationStatement",
                        "id": "ms1",
                        "status": "active",
                        "subject": {"reference": "Patient/p1"},
                        "medicationReference": {"reference": "Medication/m1"},
                        "effectiveDateTime": "2025-05-01",
                        "dosage": [
                            {
                                "text": "Einnahme: 1 Tablette (1.25 mg) 1 mal täglich morgens [1-0-0-0]",
                                "doseAndRate": [
                                    {
                                        "doseQuantity": {
                                            "value": 1.25,
                                            "unit": "mg",
                                        }
                                    }
                                ],
                                "route": {
                                    "coding": [
                                        {
                                            "system": "http://snomed.info/sct",
                                            "code": "26643006",
                                            "display": "Oral route",
                                        },
                                        {
                                            "system": "https://example.test/route",
                                            "code": "route-1",
                                            "display": "Local route",
                                        },
                                    ]
                                },
                            }
                        ],
                        "note": [
                            {"text": "Einnahme: 1 Tablette (1.25 mg) 1 mal täglich morgens [1-0-0-0]"},
                            {"text": "20251222234501+0100"},
                            {"text": "completed"},
                            {"text": "1x täglich morgens nach Zeitplan"},
                        ],
                    }
                },
            ],
        }

        cda_xml = fhir_medications_to_epic_cda(bundle)
        ns = {"hl7": "urn:hl7-org:v3"}
        root = ET.fromstring(cda_xml)

        effective_low = root.find(
            ".//hl7:substanceAdministration/hl7:effectiveTime/hl7:low",
            ns,
        )
        self.assertIsNotNone(effective_low)
        self.assertEqual(effective_low.attrib.get("value"), "20250501")

        dose_quantity = root.find(
            ".//hl7:substanceAdministration/hl7:doseQuantity",
            ns,
        )
        self.assertIsNotNone(dose_quantity)
        self.assertEqual(dose_quantity.attrib.get("value"), "1.25")
        self.assertEqual(dose_quantity.attrib.get("unit"), "mg")

        route_code = root.find(
            ".//hl7:substanceAdministration/hl7:routeCode",
            ns,
        )
        self.assertIsNotNone(route_code)
        self.assertEqual(route_code.attrib.get("code"), "26643006")
        self.assertEqual(route_code.attrib.get("codeSystem"), "2.16.840.1.113883.6.96")
        self.assertIn("https://example.test/route: route-1 (Local route)", "".join(root.itertext()))

        medication_code = root.find(
            ".//hl7:manufacturedMaterial/hl7:code",
            ns,
        )
        self.assertIsNotNone(medication_code)
        self.assertEqual(medication_code.attrib.get("nullFlavor"), "UNK")
        self.assertIsNone(medication_code.attrib.get("code"))
        self.assertEqual(medication_code.find("hl7:originalText/hl7:reference", ns).get("value"), "#med1")
        self.assertIsNone(medication_code.find("hl7:translation", ns))
        self.assertIn("urn:epc:id:sgtin: 7680485780715", "".join(root.itertext()))

        annotation_texts = {
            item.text
            for item in root.findall(
                ".//hl7:substanceAdministration/hl7:entryRelationship/hl7:act/hl7:text",
                ns,
            )
            if item.text
        }
        self.assertIn("1x täglich morgens nach Zeitplan", annotation_texts)
        self.assertNotIn("completed", annotation_texts)
        self.assertNotIn("20251222234501+0100", annotation_texts)

    @patch("services.emediplan_service.requests.get")
    def test_fetch_medication_bundle_from_fhir_server(self, mock_get):
        response = Mock()
        response.status_code = 200
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "resourceType": "Bundle",
            "type": "searchset",
            "entry": [
                {
                    "resource": {
                        "resourceType": "MedicationStatement",
                        "id": "ms1",
                    }
                }
            ],
        }
        mock_get.return_value = response

        bundle = fetch_medication_bundle_from_fhir_server(
            "http://fhir-server:8080/fhir",
            patient_id="pat-1",
            count=50,
        )

        self.assertEqual(bundle["resourceType"], "Bundle")
        self.assertEqual(bundle["type"], "searchset")

        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs["headers"]["Accept"], "application/fhir+json")

        params = kwargs["params"]
        self.assertIn(("_count", "50"), params)
        self.assertIn(("subject", "Patient/pat-1"), params)

    @patch("services.emediplan_service.requests.post")
    @patch("services.emediplan_service.build_bundle_entry")
    def test_import_emediplan_to_fhir_server(self, mock_build_bundle_entry, mock_post):
        mock_build_bundle_entry.side_effect = lambda resource: {
            "fullUrl": f"urn:uuid:{resource.get('id', 'x')}",
            "resource": resource,
            "request": {
                "method": "POST",
                "url": resource["resourceType"],
            },
        }

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "resourceType": "Bundle",
            "type": "transaction-response",
        }
        mock_post.return_value = response

        report = import_emediplan_to_fhir_server(
            self._sample_chmed16a_payload(),
            "http://fhir-server:8080/fhir",
        )

        self.assertEqual(report["status"], "imported")
        self.assertEqual(report["fhir_status"], 200)
        self.assertEqual(report["bundle_entry_count"], 3)

        kwargs = mock_post.call_args.kwargs
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/fhir+json")
        self.assertEqual(kwargs["json"]["type"], "transaction")

        entries = kwargs["json"]["entry"]
        med_stmt = next(
            item["resource"]
            for item in entries
            if item["resource"].get("resourceType") == "MedicationStatement"
        )

        self.assertTrue(
            med_stmt["subject"]["reference"].startswith("urn:uuid:"),
        )
        self.assertTrue(
            med_stmt["medicationReference"]["reference"].startswith("urn:uuid:"),
        )

    @patch("services.emediplan_service.requests.post")
    @patch("services.emediplan_service.build_bundle_entry")
    def test_import_rewrites_medication_reference_when_medication_id_is_upserted(self, mock_build_bundle_entry, mock_post):
        def build_entry(resource):
            resource_type = resource.get("resourceType")
            resource_id = resource.get("id", "x")

            if resource_type == "Medication":
                # Simulate build_bundle_entry behavior when an existing server
                # resource is found and the ID is replaced for PUT upsert.
                resource["id"] = "server-medication-id-123"

            return {
                "fullUrl": f"urn:uuid:{resource_type}-{resource_id}",
                "resource": resource,
                "request": {
                    "method": "POST",
                    "url": resource_type,
                },
            }

        mock_build_bundle_entry.side_effect = build_entry

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "resourceType": "Bundle",
            "type": "transaction-response",
        }
        mock_post.return_value = response

        report = import_emediplan_to_fhir_server(
            self._sample_chmed16a_payload(),
            "http://fhir-server:8080/fhir",
        )

        self.assertEqual(report["status"], "imported")

        entries = mock_post.call_args.kwargs["json"]["entry"]

        medication_entry = next(
            item
            for item in entries
            if item["resource"].get("resourceType") == "Medication"
        )
        med_stmt_entry = next(
            item
            for item in entries
            if item["resource"].get("resourceType") == "MedicationStatement"
        )

        self.assertEqual(
            med_stmt_entry["resource"]["medicationReference"]["reference"],
            medication_entry["fullUrl"],
        )

    @patch("services.emediplan_service.requests.post")
    @patch("services.emediplan_service.build_bundle_entry")
    def test_import_bundle_to_fhir_server_from_collection(self, mock_build_bundle_entry, mock_post):
        mock_build_bundle_entry.side_effect = lambda resource: {
            "fullUrl": f"urn:uuid:{resource.get('id', 'x')}",
            "resource": resource,
            "request": {
                "method": "POST",
                "url": resource["resourceType"],
            },
        }

        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "resourceType": "Bundle",
            "type": "transaction-response",
        }
        mock_post.return_value = response

        collection_bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Patient",
                        "id": "p1",
                    }
                }
            ],
        }

        report = import_bundle_to_fhir_server(
            collection_bundle,
            "http://fhir-server:8080/fhir",
        )

        self.assertEqual(report["status"], "imported")
        self.assertEqual(report["bundle_entry_count"], 1)
        self.assertEqual(mock_post.call_args.kwargs["json"]["type"], "transaction")

    @patch("services.emediplan_service.resolve_medication_identity")
    def test_convert_uses_terminology_display_when_mapping_available(self, mock_resolve):
        mock_resolve.return_value = {
            "id": "7680485780715",
            "id_type": 2,
            "display": "Torem 10, Tabletten",
            "gtin": "7680485780715",
            "product_number": "48578071",
            "dispensing_category": "B",
        }

        bundle = emediplan_to_fhir_bundle(self._sample_chmed16a_payload())
        medication = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Medication"
        )

        coding = medication["code"]["coding"][0]

        self.assertEqual(coding["system"], "urn:epc:id:sgtin")
        self.assertEqual(coding["code"], "7680485780715")
        self.assertEqual(coding["display"], "Torem 10, Tabletten")
        self.assertEqual(medication["code"]["text"], "Torem 10, Tabletten")
        self.assertEqual(medication["status"], "active")
        self.assertIn(
            {
                "url": "https://emediplan.ch/fhir/StructureDefinition/dispensing-category",
                "valueCode": "B",
            },
            medication["extension"],
        )
        self.assertIn(
            "http://fhir.ch/ig/ch-emed/StructureDefinition/ch-emed-medication",
            medication["meta"]["profile"],
        )

    @patch("services.emediplan_service.resolve_medication_identity")
    def test_convert_adds_snomed_and_source_coding(self, mock_resolve):
        mock_resolve.return_value = {
            "id": "7680485780715",
            "id_type": 2,
            "display": "Torem 10, Tabletten",
            "gtin": "7680485780715",
            "product_number": "48578071",
        }

        med = self._sample_emediplan_object()
        med["Medicaments"][0]["Id"] = "1551274"
        med["Medicaments"][0]["IdType"] = 3
        med["Medicaments"][0]["SnomedCode"] = "27658006"
        med["Medicaments"][0]["SnomedDisplay"] = "Amoxicillin (substance)"

        bundle = emediplan_to_fhir_bundle(
            json.dumps(med).encode("utf-8")
        )

        medication = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Medication"
        )

        coding = medication["code"]["coding"]

        self.assertIn(
            {
                "system": "urn:epc:id:sgtin",
                "code": "7680485780715",
                "display": "Torem 10, Tabletten",
            },
            coding,
        )

        self.assertIn(
            {
                "system": "https://emediplan.ch/fhir/NamingSystem/pharmacode",
                "code": "1551274",
                "display": "1551274",
            },
            coding,
        )

        self.assertIn(
            {
                "system": "http://snomed.info/sct",
                "code": "27658006",
                "display": "Amoxicillin (substance)",
            },
            coding,
        )

    @patch("services.emediplan_service.resolve_medication_identity")
    def test_convert_populates_ch_emed_medication_fields_when_available(self, mock_resolve):
        mock_resolve.return_value = {
            "id": "971867",
            "id_type": 3,
            "display": "ROACCUTAN Weichkaps 10 mg",
            "gtin": None,
            "product_number": None,
            "form": "Weichkapsel",
            "ingredient": "Isotretinoin",
            "strength": {
                "numerator": {
                    "value": 10,
                    "unit": "mg",
                },
                "denominator": {
                    "value": 1,
                    "unit": "1",
                },
            },
        }

        med = self._sample_emediplan_object()
        med["Medicaments"][0]["Id"] = "971867"
        med["Medicaments"][0]["IdType"] = 3

        bundle = emediplan_to_fhir_bundle(json.dumps(med).encode("utf-8"))

        medication = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Medication"
        )

        self.assertEqual(medication["status"], "active")
        self.assertIn(
            "http://fhir.ch/ig/ch-emed/StructureDefinition/ch-emed-medication",
            medication["meta"]["profile"],
        )
        self.assertEqual(medication["form"]["text"], "Weichkapsel")
        self.assertEqual(
            medication["ingredient"][0]["itemCodeableConcept"]["text"],
            "Isotretinoin",
        )
        self.assertEqual(
            medication["ingredient"][0]["strength"]["numerator"]["value"],
            10,
        )
        self.assertEqual(
            medication["ingredient"][0]["strength"]["numerator"]["unit"],
            "mg",
        )

    @patch("services.emediplan_service.resolve_medication_identity")
    def test_convert_dedupes_equivalent_medication_statements(self, mock_resolve):
        def resolver(id_type, raw_id):
            if raw_id in {"111", "222"}:
                return {
                    "id": "7680485780715",
                    "id_type": 2,
                    "display": "Torem 10, Tabletten",
                    "gtin": "7680485780715",
                    "product_number": "48578071",
                }

            return {
                "id": raw_id,
                "id_type": id_type,
                "display": None,
                "gtin": None,
                "product_number": None,
            }

        mock_resolve.side_effect = resolver

        med = self._sample_emediplan_object()
        med["Medicaments"] = [
            {
                "Id": "111",
                "IdType": 3,
                "Unit": "STK",
                "TkgRsn": "Bluthochdruck/Wasser",
                "Pos": [
                    {
                        "DtFrom": "2026-07-01",
                        "D": [1, 0, 0, 0],
                    }
                ],
            },
            {
                "Id": "222",
                "IdType": 3,
                "Unit": "STK",
                "TkgRsn": "Bluthochdruck/Wasser",
                "Pos": [
                    {
                        "DtFrom": "2026-07-01",
                        "D": [1, 0, 0, 0],
                    }
                ],
            },
        ]

        bundle = emediplan_to_fhir_bundle(
            json.dumps(med).encode("utf-8")
        )

        medications = [
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Medication"
        ]
        statements = [
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "MedicationStatement"
        ]

        self.assertEqual(len(medications), 1)
        self.assertEqual(len(statements), 1)
        self.assertEqual(
            statements[0]["medicationReference"]["reference"],
            next(entry["fullUrl"] for entry in bundle["entry"] if entry["resource"] == medications[0]),
        )

    def test_convert_maps_medical_data_to_observations_and_conditions(self):
        med = self._sample_emediplan_object()
        med["Patient"]["Med"] = {
            "Meas": [
                {"Type": 1, "Unit": 2, "Val": "53"},
                {"Type": 2, "Unit": 1, "Val": "158"},
            ],
            "Rc": [
                {"Id": 1, "R": [577]},
                {"Id": 3, "R": [612]},
            ],
        }

        bundle = emediplan_to_fhir_bundle(
            json.dumps(med).encode("utf-8")
        )

        patient = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Patient"
        )
        patient_ref = next(
            entry["fullUrl"] for entry in bundle["entry"] if entry["resource"] == patient
        )

        observations = [
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Observation"
        ]

        self.assertEqual(len(observations), 2)

        loinc_codes = {
            obs["code"]["coding"][0]["code"]
            for obs in observations
        }
        self.assertIn("29463-7", loinc_codes)
        self.assertIn("8302-2", loinc_codes)

        for obs in observations:
            self.assertEqual(obs["subject"]["reference"], patient_ref)

        conditions = [
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Condition"
        ]

        self.assertEqual(len(conditions), 2)

        risk_codes = {
            condition["code"]["coding"][0]["code"]
            for condition in conditions
        }
        self.assertIn("577", risk_codes)
        self.assertIn("612", risk_codes)

        for condition in conditions:
            self.assertEqual(condition["subject"]["reference"], patient_ref)

    def test_convert_maps_official_chmed16a_risk_displays(self):
        med = self._sample_emediplan_object()
        med["Patient"]["Med"] = {
            "DLstMen": "",
            "Meas": [
                {"Type": 1, "Unit": 2, "Val": "53"},
                {"Type": 2, "Unit": 1, "Val": "158"},
            ],
            "Rc": [
                {"Id": 1, "R": [577]},
                {"Id": 2},
                {"Id": 3, "R": [612]},
                {"Id": 4},
                {"Id": 5},
                {"Id": 6, "R": [555, 571]},
            ],
        }

        bundle = emediplan_to_fhir_bundle(
            json.dumps(med).encode("utf-8")
        )

        conditions = [
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"].get("resourceType") == "Condition"
        ]

        self.assertEqual(len(conditions), 4)

        risk_display_by_code = {
            condition["code"]["coding"][0]["code"]: condition["code"]["coding"][0]["display"]
            for condition in conditions
        }

        self.assertEqual(
            risk_display_by_code["577"],
            "Renal insufficiency, mild (Clcr >=60-89 ml/min)",
        )
        self.assertEqual(
            risk_display_by_code["612"],
            "Women of childbearing potential",
        )
        self.assertEqual(
            risk_display_by_code["555"],
            "Allergy to penicillins",
        )
        self.assertEqual(
            risk_display_by_code["571"],
            "Allergy to acetylsalicylic acid",
        )

    @patch("services.emediplan_service.lookup_gln")
    @patch("services.emediplan_service.resolve_medication_identity")
    def test_import_bundle_enriches_pharmacode_gtin_and_practitioner_gln(
        self,
        resolve_medication,
        lookup_gln,
    ):
        resolve_medication.return_value = {
            "id": "7680485780715",
            "id_type": 2,
            "display": "Torem 10, Tabletten",
            "gtin": "7680485780715",
            "form": "Tablette",
            "ingredient": "Torasemid",
            "strength": {
                "numerator": {"value": 10, "unit": "mg"},
                "denominator": {"value": 1, "unit": "1"},
            },
        }
        lookup_gln.return_value = {
            "name": "Max Muster",
            "given_name": "Max",
            "family_name": "Muster",
            "address": {"city": "Bern", "line": []},
        }
        bundle = {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [
                {
                    "resource": {
                        "resourceType": "Medication",
                        "code": {
                            "coding": [
                                {
                                    "system": "https://emediplan.ch/fhir/NamingSystem/pharmacode",
                                    "code": "1551274",
                                }
                            ]
                        },
                    }
                },
                {
                    "resource": {
                        "resourceType": "Practitioner",
                        "identifier": [
                            {
                                "system": "urn:oid:2.51.1.3",
                                "value": "7601009545993",
                            }
                        ],
                    }
                },
            ],
        }

        result = enrich_emediplan_bundle(bundle)
        medication = result["entry"][0]["resource"]
        practitioner = result["entry"][1]["resource"]

        self.assertIn(
            {
                "system": "urn:epc:id:sgtin",
                "code": "7680485780715",
                "display": "Torem 10, Tabletten",
            },
            medication["code"]["coding"],
        )
        self.assertIn(
            {
                "system": "urn:oid:2.51.1.1",
                "code": "7680485780715",
                "display": "Torem 10, Tabletten",
            },
            medication["code"]["coding"],
        )
        self.assertEqual(medication["code"]["text"], "Torem 10, Tabletten")
        self.assertEqual(medication["form"], {"text": "Tablette"})
        self.assertEqual(
            medication["ingredient"][0]["itemCodeableConcept"],
            {"text": "Torasemid"},
        )
        self.assertEqual(
            practitioner["name"],
            [{"family": "Muster", "given": ["Max"], "text": "Max Muster"}],
        )
        self.assertEqual(practitioner["address"], [{"city": "Bern"}])

    @patch("services.emediplan_service.lookup_gln")
    def test_refdata_name_without_family_is_skipped_for_ch_pract_1(self, lookup_gln):
        # ch-pract-1: a HumanName without family would block the HAPI import check.
        lookup_gln.return_value = {"name": "Praxis am See", "family_name": None}
        payload = self._sample_emediplan_object()
        payload["Medicaments"][0]["PrscbBy"] = "7601009545993"

        bundle = emediplan_to_fhir_bundle(json.dumps(payload).encode("utf-8"))

        practitioner = next(
            entry["resource"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Practitioner"
        )
        self.assertNotIn("name", practitioner)


if __name__ == "__main__":
    unittest.main()
