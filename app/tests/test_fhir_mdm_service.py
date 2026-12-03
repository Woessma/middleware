import unittest
from unittest.mock import Mock, patch

from services.fhir_mdm_service import (
    FhirMdmLookupError,
    FhirMdmMatchConflictError,
    MATCH_GRADE_URL,
    MDM_RECORD_STATUS_SYSTEM,
    feed_mdm_demographics,
    find_confirmed_patient_source_ids,
    find_linked_golden_id,
    find_mdm_match,
    find_mdm_matches,
    make_mdm_same_patient_matcher,
    normalize_ahvn13_format,
    reconcile_mdm_resources,
    resolve_mdm_clinical_match,
)


def match_bundle(resource, grade="certain"):
    return {
        "resourceType": "Bundle",
        "entry": [
            {
                "resource": resource,
                "search": {
                    "extension": [
                        {"url": MATCH_GRADE_URL, "valueCode": grade},
                    ],
                },
            },
        ],
    }


def golden_patient(patient_id):
    return {
        "resourceType": "Patient",
        "id": patient_id,
        "meta": {"tag": [{"system": MDM_RECORD_STATUS_SYSTEM, "code": "GOLDEN_RECORD"}]},
    }


def match_link(source_id, golden_id):
    return {
        "name": "link",
        "part": [
            {"name": "sourceResourceId", "valueString": f"Patient/{source_id}"},
            {"name": "goldenResourceId", "valueString": f"Patient/{golden_id}"},
            {"name": "matchResult", "valueString": "MATCH"},
        ],
    }


class FhirMdmServiceTests(unittest.TestCase):
    @patch("services.fhir_mdm_service.requests.post")
    def test_patient_uses_server_level_mdm_match_and_returns_certain_match(self, post):
        response = Mock()
        response.json.return_value = match_bundle(golden_patient("golden-1"))
        post.return_value = response

        match = find_mdm_match({"resourceType": "Patient", "name": [{"family": "Test"}]})

        self.assertEqual(match["id"], "golden-1")
        self.assertEqual(
            post.call_args.args[0],
            "http://fhir-server:8080/fhir/$mdm-match",
        )
        self.assertEqual(
            post.call_args.kwargs["json"]["parameter"],
            [
                {
                    "name": "resource",
                    "resource": {
                        "resourceType": "Patient",
                        "name": [{"family": "Test"}],
                    },
                },
                {"name": "resourceType", "valueString": "Patient"},
            ],
        )

    @patch("services.fhir_mdm_service.requests.get")
    @patch("services.fhir_mdm_service.find_mdm_matches")
    def test_source_and_golden_hits_are_one_only_when_confirmed_link_agrees(self, matches, get):
        source = {"resourceType": "Patient", "id": "source-1"}
        golden = golden_patient("golden-1")
        matches.return_value = [
            {"resource": hit, "grade": "certain"} for hit in (source, golden)
        ]
        get.return_value.json.return_value = {
            "resourceType": "Parameters",
            "parameter": [match_link("source-1", "golden-1")],
        }
        self.assertEqual(find_mdm_match({"resourceType": "Patient"}), golden)
        self.assertEqual(get.call_args.kwargs["params"]["resourceId"], "Patient/source-1")
        self.assertEqual(get.call_args.kwargs["params"]["matchResult"], "MATCH")

        for links in ([match_link("source-1", "golden-2")], []):
            with self.subTest(links=links):
                get.return_value.json.return_value["parameter"] = links
                with self.assertRaises(FhirMdmMatchConflictError):
                    find_mdm_match({"resourceType": "Patient"})

    @patch("services.fhir_mdm_service.requests.get")
    @patch("services.fhir_mdm_service.find_mdm_matches")
    def test_source_only_hit_loads_its_golden_resource(self, matches, get):
        source = {"resourceType": "Patient", "id": "source-1"}
        golden = golden_patient("golden-1")
        matches.return_value = [{"resource": source, "grade": "certain"}]
        get.side_effect = [
            Mock(**{"json.return_value": {
                "resourceType": "Parameters",
                "parameter": [match_link("source-1", "golden-1")],
            }}),
            Mock(**{"json.return_value": golden}),
        ]
        self.assertEqual(find_mdm_match({"resourceType": "Patient"}), golden)
        self.assertTrue(get.call_args.args[0].endswith("/Patient/golden-1"))

    @patch("services.fhir_mdm_service.requests.post")
    def test_non_patient_uses_server_level_mdm_match(self, post):
        response = Mock()
        response.json.return_value = match_bundle(
            {"resourceType": "Organization", "id": "golden-org"}
        )
        post.return_value = response

        matches = find_mdm_matches({"resourceType": "Organization", "name": "Clinic"})

        self.assertEqual(matches[0]["resource"]["id"], "golden-org")
        self.assertEqual(
            post.call_args.args[0],
            "http://fhir-server:8080/fhir/$mdm-match",
        )
        self.assertEqual(
            post.call_args.kwargs["json"]["parameter"][1],
            {"name": "resourceType", "valueString": "Organization"},
        )

    @patch("services.fhir_mdm_service.requests.post")
    def test_possible_match_is_a_conflict(self, post):
        response = Mock()
        response.json.return_value = match_bundle(
            {"resourceType": "Practitioner", "id": "practitioner-1"},
            grade="probable",
        )
        post.return_value = response

        with self.assertRaises(FhirMdmMatchConflictError):
            find_mdm_match({"resourceType": "Practitioner"})

    @patch("services.fhir_mdm_service.find_mdm_matches")
    def test_possible_golden_cohit_of_the_certain_match_is_tolerated(self, matches):
        """Seit ch-golden-v5: Golden ohne Identifier erscheint als possible."""
        golden = golden_patient("golden-1")
        matches.return_value = [
            {"resource": golden, "grade": "certain"},
            {"resource": {**golden_patient("golden-1")}, "grade": "possible"},
        ]
        self.assertEqual(find_mdm_match({"resourceType": "Patient"}), golden)

    @patch("services.fhir_mdm_service.find_linked_golden_id")
    @patch("services.fhir_mdm_service.find_mdm_matches")
    def test_possible_match_on_other_golden_still_conflicts(self, matches, linked):
        matches.return_value = [
            {"resource": golden_patient("golden-1"), "grade": "certain"},
            {"resource": {"resourceType": "Patient", "id": "source-9"}, "grade": "possible"},
        ]
        linked.return_value = "golden-2"
        with self.assertRaises(FhirMdmMatchConflictError):
            find_mdm_match({"resourceType": "Patient"})

    @patch("services.fhir_mdm_service.requests.post")
    def test_invalid_match_response_fails_closed(self, post):
        response = Mock()
        response.json.return_value = {
            "resourceType": "Bundle",
            "entry": [
                {"resource": {"resourceType": "Patient", "id": "p1"}, "search": {}},
            ],
        }
        post.return_value = response

        with self.assertRaises(FhirMdmLookupError):
            find_mdm_match({"resourceType": "Patient"})

    @patch("services.fhir_mdm_service.requests.post")
    def test_incomplete_or_malformed_match_results_fail_closed(self, post):
        response = post.return_value
        bundle = match_bundle(golden_patient("golden-1"))
        for invalid_links in (
            [{"relation": "next", "url": "http://example.test/next"}],
            [{}],
            None,
        ):
            with self.subTest(links=invalid_links):
                response.json.return_value = {**bundle, "link": invalid_links}
                with self.assertRaises(FhirMdmLookupError):
                    find_mdm_match({"resourceType": "Patient"})
        response.json.return_value = {"resourceType": "Bundle", "entry": ""}
        with self.assertRaises(FhirMdmLookupError):
            find_mdm_match({"resourceType": "Patient"})

    @patch("services.fhir_mdm_service.feed_mdm_demographics")
    @patch("services.fhir_mdm_service.resolve_mdm_clinical_match")
    def test_reconcile_removes_matched_entries_and_rewrites_references(self, resolve, feed):
        resolve.return_value = {"resourceType": "Patient", "id": "clinical-1"}
        patient_entry = {
            "fullUrl": "urn:uuid:source-patient",
            "resource": {"resourceType": "Patient", "id": "source-patient"},
        }
        observation_entry = {
            "resource": {
                "resourceType": "Observation",
                "subject": {"reference": "urn:uuid:source-patient"},
            },
        }
        bundle = {
            "resourceType": "Bundle",
            "entry": [patient_entry, observation_entry],
        }

        reference_map = reconcile_mdm_resources(bundle)

        self.assertEqual(reference_map["Patient/source-patient"], "Patient/clinical-1")
        self.assertEqual(reference_map["urn:uuid:source-patient"], "Patient/clinical-1")
        self.assertEqual(bundle["entry"], [observation_entry])
        self.assertEqual(
            observation_entry["resource"]["subject"]["reference"],
            "Patient/clinical-1",
        )
        feed.assert_called_once_with(patient_entry["resource"])


class MdmSamePatientMatcherTests(unittest.TestCase):
    def test_matches_only_identical_clinical_references(self):
        matcher = make_mdm_same_patient_matcher()

        self.assertTrue(matcher("Patient/clinical-1", "Patient/clinical-1"))
        self.assertFalse(matcher("Patient/clinical-1", "Patient/clinical-2"))

    def test_rejects_invalid_references(self):
        matcher = make_mdm_same_patient_matcher()

        self.assertFalse(matcher("Observation/1", "Patient/clinical-1"))
        self.assertFalse(matcher("Patient/bad id", "Patient/bad id"))
        self.assertFalse(matcher("Patient/clinical-1", "Observation/1"))


class ConfirmedMdmLinkTests(unittest.TestCase):
    @patch("services.fhir_mdm_service.requests.get")
    def test_source_link_requires_one_unambiguous_complete_link(self, get):
        response = get.return_value
        response.json.return_value = {"resourceType": "Parameters"}
        self.assertIsNone(find_linked_golden_id("Patient", "source-1"))
        link = match_link("source-1", "golden-1")
        for parameters in (
            [link, link],
            [link, match_link("source-1", "golden-2")],
            [link, {"name": "next", "valueString": "next-page"}],
        ):
            with self.subTest(parameters=parameters):
                response.json.return_value["parameter"] = parameters
                with self.assertRaises(FhirMdmMatchConflictError):
                    find_linked_golden_id("Patient", "source-1")

    @patch("services.fhir_mdm_service.requests.get")
    def test_rejects_malformed_or_ambiguous_link_fields(self, get):
        link = match_link("source-1", "golden-1")
        possible_link = match_link("source-1", "golden-1")
        possible_link["part"][2]["valueString"] = "POSSIBLE_MATCH"
        invalid_links = [
            {"name": "link", "part": link["part"] + [
                {"name": "goldenResourceId", "valueString": "Patient/golden-2"},
            ]},
            match_link("other-source", "golden-1"),
            match_link("source-1", "source-1"),
            possible_link,
            {"name": "link", "part": None},
            {},
        ]
        for invalid in invalid_links:
            with self.subTest(invalid=invalid):
                get.return_value.json.return_value = {
                    "resourceType": "Parameters", "parameter": [invalid],
                }
                with self.assertRaises(FhirMdmLookupError):
                    find_linked_golden_id("Patient", "source-1")

    @patch("services.fhir_mdm_service.find_linked_golden_id")
    @patch("services.fhir_mdm_service.requests.get")
    def test_golden_links_require_unique_sources_and_verified_reverse_links(self, get, reverse):
        get.return_value.status_code = 200
        link = match_link("source-1", "golden-1")
        get.return_value.json.return_value = {
            "resourceType": "Parameters", "parameter": [link],
        }
        reverse.return_value = "golden-1"
        self.assertEqual(find_confirmed_patient_source_ids("golden-1"), ["source-1"])
        reverse.return_value = "golden-2"
        with self.assertRaises(FhirMdmMatchConflictError):
            find_confirmed_patient_source_ids("golden-1")
        get.return_value.json.return_value["parameter"] = [link, link]
        with self.assertRaises(FhirMdmMatchConflictError):
            find_confirmed_patient_source_ids("golden-1")
        get.return_value.json.return_value["parameter"] = [
            link, {"name": "next", "valueString": "next-page"},
        ]
        with self.assertRaises(FhirMdmLookupError):
            find_confirmed_patient_source_ids("golden-1")


class MdmBaseRoutingTests(unittest.TestCase):
    """MDM operations must target the separate MPI (MDM_BASE), not FHIR_BASE."""

    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.post")
    def test_mdm_match_defaults_to_mdm_base(self, post):
        response = Mock()
        response.json.return_value = {"resourceType": "Bundle", "entry": []}
        post.return_value = response

        find_mdm_matches({"resourceType": "Patient"})

        self.assertEqual(
            post.call_args.args[0],
            "http://mpi-server:8080/fhir/$mdm-match",
        )

    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.get")
    def test_query_links_default_to_mdm_base(self, get):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "resourceType": "Parameters", "parameter": [],
        }

        self.assertIsNone(find_linked_golden_id("Patient", "source-1"))
        self.assertEqual(
            get.call_args.args[0],
            "http://mpi-server:8080/fhir/$mdm-query-links",
        )

        self.assertEqual(find_confirmed_patient_source_ids("golden-1"), [])
        self.assertEqual(
            get.call_args.args[0],
            "http://mpi-server:8080/fhir/$mdm-query-links",
        )


class MpiFeedAndResolutionTests(unittest.TestCase):
    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.put")
    def test_feed_upserts_demographic_subset_conditionally(self, put):
        put.return_value.json.return_value = {"resourceType": "Patient", "id": "mpi-1"}
        resource = {
            "resourceType": "Patient",
            "id": "clinical-42",
            "identifier": [
                {"system": "urn:oid:2.16.756.5.32", "value": "7561234567897"},
                {"system": "urn:source-a", "value": "A-4711"},
            ],
            "name": [{"family": "Muster"}],
            "birthDate": "1980-05-14",
            "photo": [{"data": "binary"}],
        }

        self.assertEqual(feed_mdm_demographics(resource), "mpi-1")

        self.assertEqual(put.call_args.args[0], "http://mpi-server:8080/fhir/Patient")
        self.assertEqual(
            put.call_args.kwargs["params"],
            {
                "identifier": [
                    "urn:oid:2.16.756.5.32|7561234567897",
                    "urn:source-a|A-4711",
                ],
            },
        )
        body = put.call_args.kwargs["json"]
        self.assertNotIn("id", body)
        self.assertNotIn("photo", body)
        self.assertEqual(body["name"], [{"family": "Muster"}])
        self.assertEqual(body["birthDate"], "1980-05-14")

    @patch("services.fhir_mdm_service.requests.put")
    def test_feed_skips_resources_without_identifier(self, put):
        self.assertIsNone(
            feed_mdm_demographics({"resourceType": "Patient", "name": [{"family": "X"}]})
        )
        put.assert_not_called()

    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.put")
    def test_feed_filters_technical_and_sensitive_epic_identifiers(self, put):
        put.return_value.json.return_value = {"resourceType": "Patient", "id": "mpi-9"}
        resource = {
            "resourceType": "Patient",
            "identifier": [
                {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.3.688884.100", "value": "FHRLKWL8GC2VVFS"},
                {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.2.698084", "value": "Z4575"},
                {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.2.698084", "value": "     Z4575"},
                {"system": "http://open.epic.com/FHIR/StructureDefinition/patient-fhir-id", "value": "e63wRTb"},
                {"system": "http://open.epic.com/FHIR/StructureDefinition/patient-dstu2-fhir-id", "value": "T81lum"},
                {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.3.878082.110", "value": "MYCHARTTEDDY"},
                {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.2.878082", "value": "19"},
                {"system": "https://open.epic.com/FHIR/StructureDefinition/PayerMemberId", "value": "530002010"},
                {"system": "urn:oid:2.16.840.1.113883.4.1", "value": "437-32-4199"},
            ],
            "name": [{"family": "Mychart"}],
        }

        self.assertEqual(feed_mdm_demographics(resource), "mpi-9")

        expected = [
            {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.3.688884.100", "value": "FHRLKWL8GC2VVFS"},
            {"system": "urn:oid:1.2.840.114350.1.13.0.1.7.2.698084", "value": "Z4575"},
        ]
        self.assertEqual(put.call_args.kwargs["json"]["identifier"], expected)
        self.assertEqual(
            put.call_args.kwargs["params"]["identifier"],
            [f"{item['system']}|{item['value']}" for item in expected],
        )

    @patch("services.fhir_mdm_service.find_existing_resource_by_identifier")
    @patch("services.fhir_mdm_service.find_mdm_match")
    def test_resolve_merges_golden_and_own_identifiers_for_clinical_lookup(self, match, search):
        match.return_value = {
            "resourceType": "Patient",
            "id": "golden-1",
            "identifier": [
                {"system": "urn:a", "value": "1"},
                {"system": "urn:b", "value": "2"},
            ],
        }
        search.return_value = {"resourceType": "Patient", "id": "clinical-7"}
        resource = {
            "resourceType": "Patient",
            "identifier": [
                {"system": "urn:b", "value": "2"},
                {"system": "urn:c", "value": "3"},
            ],
        }

        self.assertEqual(resolve_mdm_clinical_match(resource)["id"], "clinical-7")

        self.assertEqual(
            search.call_args.args[0]["identifier"],
            [
                {"system": "urn:a", "value": "1"},
                {"system": "urn:b", "value": "2"},
                {"system": "urn:c", "value": "3"},
            ],
        )

    @patch("services.fhir_mdm_service.find_existing_resource_by_identifier")
    @patch("services.fhir_mdm_service.find_mdm_match", return_value=None)
    def test_resolve_returns_none_without_mpi_identity(self, match, search):
        self.assertIsNone(
            resolve_mdm_clinical_match(
                {"resourceType": "Patient", "identifier": [{"system": "urn:a", "value": "1"}]}
            )
        )
        search.assert_not_called()

    def test_ahvn13_format_normalization_is_write_path_wide(self):
        self.assertEqual(normalize_ahvn13_format("756.1234.5678.97"), "7561234567897")
        # Format-Normalisierung auch bei falscher Pruefziffer (Validitaet prueft der MPI-Feed)
        self.assertEqual(normalize_ahvn13_format("756.4231.6587.09"), "7564231658709")
        self.assertEqual(normalize_ahvn13_format("keine-ahv"), "keine-ahv")

    @patch("services.fhir_mdm_service.feed_mdm_demographics")
    @patch("services.fhir_mdm_service.resolve_mdm_clinical_match", return_value=None)
    def test_reconcile_normalizes_ahvn13_in_bundle(self, resolve, feed):
        patient = {
            "resourceType": "Patient",
            "identifier": [{"system": "urn:oid:2.16.756.5.32", "value": "756.1234.5678.97"}],
        }
        bundle = {"resourceType": "Bundle", "entry": [{"resource": patient}]}

        reconcile_mdm_resources(bundle)

        self.assertEqual(patient["identifier"][0]["value"], "7561234567897")


    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.put")
    def test_feed_normalizes_and_validates_ahvn13_and_drops_volatile_uuids(self, put):
        put.return_value.json.return_value = {"resourceType": "Patient", "id": "mpi-11"}
        resource = {
            "resourceType": "Patient",
            "identifier": [
                # gueltig, Punktformat -> normalisiert auf 13 Ziffern
                {"system": "urn:oid:2.16.756.5.32", "value": "756.1234.5678.97"},
                # Pruefziffer falsch (VACD-Demodaten) -> verworfen
                {"system": "urn:oid:2.16.756.5.32", "value": "756.4231.6587.09"},
                # volatile Ressourcen-UUID -> verworfen
                {"system": "urn:ietf:rfc:3986", "value": "urn:uuid:a80c6e86"},
                # stabile Quell-ID des VACD-Systems -> bleibt
                {"system": "urn:che:epr:ch-vacd:ehr-id", "value": "urn:uuid:274f4ca9"},
            ],
            "name": [{"family": "Beispiel"}],
        }

        self.assertEqual(feed_mdm_demographics(resource), "mpi-11")

        self.assertEqual(put.call_args.kwargs["json"]["identifier"], [
            {"system": "urn:oid:2.16.756.5.32", "value": "7561234567897"},
            {"system": "urn:che:epr:ch-vacd:ehr-id", "value": "urn:uuid:274f4ca9"},
        ])

    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.post")
    def test_match_probe_uses_normalized_identifiers(self, post):
        response = Mock()
        response.json.return_value = {"resourceType": "Bundle", "entry": []}
        post.return_value = response

        find_mdm_matches({
            "resourceType": "Patient",
            "identifier": [
                {"system": "urn:oid:2.16.756.5.32", "value": "756.1234.5678.97"},
                {"system": "urn:ietf:rfc:3986", "value": "urn:uuid:x"},
            ],
        })

        probe = post.call_args.kwargs["json"]["parameter"][0]["resource"]
        self.assertEqual(probe["identifier"], [
            {"system": "urn:oid:2.16.756.5.32", "value": "7561234567897"},
        ])


    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.put")
    def test_feed_adds_german_transliteration_name_aliases(self, put):
        put.return_value.json.return_value = {"resourceType": "Patient", "id": "mpi-12"}
        resource = {
            "resourceType": "Patient",
            "identifier": [{"system": "urn:a", "value": "1"}],
            "name": [{"family": "Wöss", "given": ["Jürg"]}],
        }

        feed_mdm_demographics(resource)

        self.assertEqual(put.call_args.kwargs["json"]["name"], [
            {"family": "Wöss", "given": ["Jürg"]},
            {"family": "Woess", "given": ["Juerg"]},
        ])
        # Original bleibt unveraendert (Alias nur im MPI)
        self.assertEqual(resource["name"], [{"family": "Wöss", "given": ["Jürg"]}])

    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.put")
    def test_feed_adds_no_alias_without_umlauts(self, put):
        put.return_value.json.return_value = {"resourceType": "Patient", "id": "mpi-13"}
        feed_mdm_demographics({
            "resourceType": "Patient",
            "identifier": [{"system": "urn:a", "value": "1"}],
            "name": [{"family": "Révész", "given": ["Hélène"]}],
        })
        self.assertEqual(put.call_args.kwargs["json"]["name"],
                         [{"family": "Révész", "given": ["Hélène"]}])

    @patch("services.fhir_mdm_service.MDM_BASE", "http://mpi-server:8080/fhir")
    @patch("services.fhir_mdm_service.requests.post")
    def test_match_probe_includes_name_aliases(self, post):
        response = Mock()
        response.json.return_value = {"resourceType": "Bundle", "entry": []}
        post.return_value = response

        find_mdm_matches({
            "resourceType": "Patient",
            "name": [{"family": "Böh", "given": ["Örs"]}],
            "birthDate": "1980-05-05",
        })

        probe = post.call_args.kwargs["json"]["parameter"][0]["resource"]
        self.assertEqual(probe["name"], [
            {"family": "Böh", "given": ["Örs"]},
            {"family": "Boeh", "given": ["Oers"]},
        ])


if __name__ == "__main__":
    unittest.main()
