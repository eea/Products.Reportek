from .common import BaseUnitTest
from unittest.mock import Mock
from .utils import create_fake_root, makerequest

from Products.Reportek.constants import DATAFLOW_MAPPINGS
from Products.Reportek.DataflowMappings import DataflowMappings
from Products.Reportek.DataflowMappingsRecord import DataflowMappingsRecord


class DFMTestCase(BaseUnitTest):
    tid = DATAFLOW_MAPPINGS

    def setUp(self):
        self.app = makerequest(create_fake_root())
        dm = DataflowMappings()
        self.app._setObject(self.tid, dm)
        self.mappings = self.app[self.tid]

    def add_mapping(self, oid, *args, **kwargs):
        ob = DataflowMappingsRecord(oid, title=args[0], dataflow_uri=args[1])
        self.mappings._setObject(oid, ob)

        mapping = []
        for schema in args[2]:
            if schema:
                mapping.append({"url": schema, "name": "x", "has_webform": False})

        for schema in args[3]:
            if schema:
                mapping.append({"url": schema, "name": "x", "has_webform": True})
        self.mappings[oid].mapping = {"schemas": mapping}

    def test_add_multiple_dataflow_mappings(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test", "test title", obligation, [schema1, schema2], [])
        self.mappings.getSchemasForDataflows(obligation, catalog=False)
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        # Must return empty list as there are no webforms
        self.assertEqual(
            [],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_add_multiple_dataflow_mappings_with_webform(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test1", "test title", obligation, [], [schema1, schema2])
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        # Must return list of schemas with webforms
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_add_multiple_dataflow_mappings_one_with_webform(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("with_form", "test title", obligation, [schema1], [schema2])

        # Must return all - two
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        # Must return list of schemas with webforms - one
        self.assertEqual(
            [schema2],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_multiple_schemas(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test", "test title", obligation, [schema1, schema2], [])
        self.assertTrue(hasattr(self.mappings, "test"))

        self.assertEqual(
            [schema1, schema2],
            self.mappings.test.getSchemasForDataflows(obligation, catalog=False),
        )

    def test_add_schema(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test", "test title", obligation, [schema1], [])
        self.assertTrue(hasattr(self.mappings, "test"))
        request = Mock(form=dict(schema=schema2, name="schema2"))
        self.mappings.test.add_schema(request)
        self.assertEqual(
            [schema1, schema2],
            self.mappings.test.getSchemasForDataflows(obligation, catalog=False),
        )

    def test_delete_schemas(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"
        # never added; delete_schemas should hold robust though
        schema3 = "http://schema.xx/schema3.xsd"

        self.add_mapping("test", "test title", obligation, [schema1, schema2], [])
        self.assertTrue(hasattr(self.mappings, "test"))
        self.assertEqual(
            [schema1, schema2],
            self.mappings.test.getSchemasForDataflows(obligation, catalog=False),
        )
        request = Mock(form=dict(ids=[schema1, schema3]))
        self.mappings.test.delete_schemas(request)
        self.assertEqual(
            [schema2],
            self.mappings.test.getSchemasForDataflows(obligation, catalog=False),
        )

    def test_edit_add(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        self.add_mapping("test", "test title", obligation, [], [])

        self.mappings.test._edit = Mock()
        self.mappings.test.add_schema = Mock()
        request = Mock(method="POST", form=dict(add=True))
        self.mappings.test.edit(request)
        self.assertTrue(self.mappings.test.add_schema.called)
        self.assertTrue(self.mappings.test._edit.called)

    def test_edit_delete(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        self.add_mapping("test", "test title", obligation, [], [])

        self.mappings.test._edit = Mock()
        self.mappings.test.delete_schemas = Mock()
        request = Mock(method="POST", form=dict(delete=True))
        self.mappings.test.edit(request)
        self.assertTrue(self.mappings.test.delete_schemas.called)
        self.assertTrue(self.mappings.test._edit.called)

    def test_edit_update(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        self.add_mapping("test", "test title", obligation, [schema1], [])
        newTitle = "new test title"
        newObligation = "http://rod.eionet.eu.int/obligations/22_new"

        self.mappings.test._edit = Mock()
        # self.mappings.test.delete_schemas = Mock()
        request = Mock(
            method="POST",
            form=dict(update=True, dataflow_uris=newObligation, title=newTitle),
        )
        self.mappings.test.edit(request)
        self.assertEqual(newTitle, self.mappings.test.title)
        self.assertEqual(newObligation, self.mappings.test.dataflow_uri)
        self.assertTrue(self.mappings.test._edit.called)

    def test_multiple_records(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        new_obligation = "http://rod.eionet.eu.int/obligations/24"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test1", "test title", obligation, [schema1, schema2], [])
        self.add_mapping("test2", "test title", new_obligation, [], [schema2])

        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        self.assertEqual(
            [],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_same_schema_multiple_obligations(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test", "test title", obligation, [], [schema1, schema2])
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        # Must return list of schemas with webforms
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_two_mappings_same_obligation(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema = "http://schema.xx/schema.xsd"
        schema_with_form = "http://schema.xx/SCHEMAWITHFORM.xsd"

        self.add_mapping("test", "test title", obligation, [schema], [schema_with_form])

        # Must return all - two
        self.assertEqual(
            [schema, schema_with_form],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        # Must return list of schemas with webforms - one
        self.assertEqual(
            [schema_with_form],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_two_mappings_with_empty_schema(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"

        self.add_mapping("test1", "test title", obligation, [schema1, schema2, ""], [])
        self.assertEqual(
            [schema1, schema2],
            self.mappings.getSchemasForDataflows(obligation, catalog=False),
        )

        # Must return empty list as there are no webforms for obl. 22
        self.assertEqual(
            [],
            self.mappings.getSchemasForDataflows(
                obligation, web_form_only=True, catalog=False
            ),
        )

    def test_getSchemaObjectsForDataflow_from_the_catalog(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"
        schema3 = "http://schema.xx/schema3.xsd"
        self.add_mapping("test1", "test title", obligation, [schema1], [schema2])
        self.add_mapping("test2", "test title", obligation, [], [schema3])
        brains = [
            Mock(getObject=Mock(return_value=self.mappings[oid]))
            for oid in ("test1", "test2")
        ]
        self.mappings.get_dataflow_mapping_records = Mock(return_value=brains)

        every = self.mappings.getSchemaObjectsForDataflows(obligation, False)
        self.assertEqual([s["url"] for s in every], [schema1, schema2, schema3])
        with_webforms = self.mappings.getSchemaObjectsForDataflows(obligation, True)
        self.assertEqual([s["url"] for s in with_webforms], [schema2, schema3])
        self.mappings.get_dataflow_mapping_records.assert_called_with(
            obligation, True, True
        )

    def test_getSchemaObjectsForDataflow(self):
        obligation = "http://rod.eionet.eu.int/obligations/22"
        schema1 = "http://schema.xx/schema1.xsd"
        schema2 = "http://schema.xx/schema2.xsd"
        self.add_mapping("test1", "test title", obligation, [schema1], [schema2])
        expected = [
            {"has_webform": False, "name": "x", "url": schema1},
            {"has_webform": True, "name": "x", "url": schema2},
        ]

        results = list(
            self.mappings.getSchemaObjectsForDataflows(obligation, False, catalog=False)
        )
        self.assertEqual(expected, results)
