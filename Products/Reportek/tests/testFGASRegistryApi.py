# -*- coding: utf-8 -*-

import json

from .common import BaseTest
from unittest.mock import Mock, patch

from Products.Reportek.Collection import Collection
from Products.Reportek.RegistryManagement import FGASRegistryAPI


class FGASRegistryAPITest(BaseTest):
    userDetailInput = """{"reporter":
    [{"company_id": 1234,
      "name": "Blă Brul",
      "country": "RO",
      "domain": "FGAS",
      "collection_id": "fgas30001",
      "country_history": [
        "UK"
        ]
      },
     {"company_id": 12345,
      "name": "Blâ Brul",
      "country": "RO",
      "domain": "FGAS",
      "collection_id": null}
    ]}
    """

    def afterSetUp(self):
        super(FGASRegistryAPITest, self).afterSetUp()
        api = FGASRegistryAPI("FGASRegistryAPI", "http://localhost:5000")
        self.root._setObject("api", api)
        # create the previous collection
        Collection.getCountryName = Mock(return_value="United Kingdom")
        fgases = Collection(id="fgases")
        gb = Collection(id="gb")
        fgases._setObject(gb.id, gb)
        fgas30001 = Collection(id="fgas30001")
        gb._setObject(fgas30001.id, fgas30001)
        self.root._setObject(fgases.id, fgases)

    @patch("requests.get")
    def test_getCollectionPaths(self, req_mock):
        rsp = Mock()
        req_mock.return_value = rsp
        rsp.status_code = 200
        rsp.text = self.userDetailInput
        rsp.json = Mock(return_value=json.loads(rsp.text))

        username = "vasile"
        expectedPaths = {
            "audit_paths": [],
            "paths": ["fgases/ro/fgas30001", "fgases/ro/12345"],
            "prev_paths": ["fgases/gb/fgas30001"],
        }

        paths = self.root.api.getCollectionPaths(username)

        self.assertEqual(
            req_mock.call_args[0][0],
            self.root.api.baseUrl + "/user/" + username + "/companies",
        )
        self.assertEqual(paths, expectedPaths)


class LoadCollectionPathsTest(BaseTest):
    """The collection paths of a user, from the registry's answer."""

    def afterSetUp(self):
        super().afterSetUp()
        self.api = FGASRegistryAPI("FGASRegistryAPI", "http://localhost:5000")

    def load(self, data, status_code=200):
        response = Mock(status_code=status_code)
        response.json = Mock(return_value=data)
        self.api._lookup = Mock(return_value=response)
        with patch("Products.Reportek.RegistryManagement.logger") as logger:
            result = self.api._loadCollectionPaths("vasile")
        return result, logger

    @staticmethod
    def company(**fields):
        company = {
            "company_id": 1,
            "country": "RO",
            "domain": "FGAS",
            "collection_id": None,
        }
        company.update(fields)
        return company

    def test_an_answer_that_is_not_ok_has_no_paths(self):
        (paths, answered), _logger = self.load({}, status_code=404)
        self.assertEqual(paths, {"paths": [], "prev_paths": [], "audit_paths": []})
        self.assertFalse(answered)

    def test_a_list_is_the_companies_of_a_reporter(self):
        (paths, answered), _logger = self.load([self.company()])
        self.assertEqual(paths["paths"], ["fgases/ro/1"])
        self.assertTrue(answered)

    def test_an_auditor_has_the_verification_envelopes(self):
        (paths, _answered), _logger = self.load(
            {
                "reporter": [self.company()],
                "auditor": [
                    {"verification_envelope_url": "/fgases/ro/1/env1"},
                    {"verification_envelope_url": "fgases/de/2/env2"},
                    {"verification_envelope_url": ""},
                    {},
                ],
            }
        )
        self.assertEqual(paths["audit_paths"], ["fgases/ro/1/env1", "fgases/de/2/env2"])
        # an auditor's answer is not read for the reporter's companies
        self.assertEqual(paths["paths"], [])

    def test_a_represented_company_is_under_its_representative_country(self):
        (paths, _answered), _logger = self.load(
            {"reporter": [self.company(country="CN", representative_country="DE")]}
        )
        self.assertEqual(paths["paths"], ["fgases/de/1"])

    def test_former_representatives_give_previous_paths(self):
        company = self.company(
            represent_history=[
                {"address": {"country": {"code": "EL"}}},
                {"address": {}},
                {},
            ],
            country_history=["UK"],
        )
        (paths, _answered), _logger = self.load({"reporter": [company]})
        self.assertEqual(paths["prev_paths"], ["fgases/gr/1", "fgases/gb/1"])

    def test_company_data_that_gives_no_path_is_logged(self):
        companies = [
            self.company(domain="OTHER", country_history=["DE"]),
            {"country": "RO"},
            self.company(company_id=2),
        ]
        (paths, _answered), logger = self.load({"reporter": companies})
        self.assertEqual(paths["paths"], ["fgases/ro/2"])
        # a previous path that cannot be formed is kept as None
        self.assertEqual(paths["prev_paths"], [None])
        self.assertEqual(logger.warning.call_count, 3)
