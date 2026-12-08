"""The URLs of files and envelopes Reportek sends to the services it calls
(converters, QA) are on REPORTEK_SITE_URL when it is set, not on the host the
request names: a service fetches what they point to."""

import unittest
from unittest.mock import MagicMock, Mock, patch

from Products.Reportek import config, qa
from Products.Reportek.RepUtils import service_url

from .test_qa import QATestBase

SITE = "https://cdr.example"
# what a request with "Host: 127.0.0.1:8123" makes absolute_url
REQUEST_HOST = "http://127.0.0.1:8123"


def on_site(url=SITE):
    return patch.object(config, "REPORTEK_SITE_URL", url)


class Item:
    def __init__(self, path):
        self.path = path

    def absolute_url(self):
        return REQUEST_HOST + self.path

    def absolute_url_path(self):
        return self.path

    def xml(self):
        pass


class ServiceUrlTest(unittest.TestCase):
    def test_without_a_site_url_that_of_the_request(self):
        with on_site(""):
            self.assertEqual(
                service_url(Item("/env/a.xml")), REQUEST_HOST + "/env/a.xml"
            )

    def test_on_the_site_url(self):
        with on_site():
            self.assertEqual(service_url(Item("/env/a.xml")), SITE + "/env/a.xml")
            self.assertEqual(service_url(Item("/")), SITE + "/")

    def test_a_method_of_an_object(self):
        envelope = Item("/env")
        with on_site():
            self.assertEqual(service_url(envelope.xml), SITE + "/env/xml")
        with on_site(""):
            self.assertEqual(service_url(envelope.xml), REQUEST_HOST + "/env/xml")

    def test_the_setting_is_read_from_the_environment(self):
        import importlib

        try:
            with patch.dict(
                "os.environ", {"REPORTEK_SITE_URL": " https://x.example/ "}
            ):
                importlib.reload(config)
                self.assertEqual(config.REPORTEK_SITE_URL, "https://x.example")
        finally:
            # as the environment of the tests has it
            importlib.reload(config)


class RemoteConverterTest(unittest.TestCase):
    """The case of the report: a public file, a request naming an internal
    host."""

    def converter(self):
        from Products.Reportek.Converter import RemoteConverter

        conv = RemoteConverter("xml")
        conv.api_url = "https://remote-converter.example/api"
        conv.REQUEST = Mock()
        conv.REQUEST.RESPONSE.headers = {}
        return conv

    def response(self):
        response = MagicMock(headers={}, content=b"converted")
        response.iter_content = Mock(return_value=iter([b"converted"]))
        return response

    @patch("Products.Reportek.Converter.requests")
    def test_the_converter_fetches_the_file_on_the_site(self, mock_requests):
        mock_requests.post.return_value = self.response()
        with on_site():
            self.converter().convert(Item("/public.xml"))
        sent = mock_requests.post.call_args[1]["data"]
        self.assertEqual(sent, {"convert_id": "xml", "url": SITE + "/public.xml"})

    @patch("Products.Reportek.Converter.requests")
    def test_for_scripts_too(self, mock_requests):
        mock_requests.post.return_value = self.response()
        with on_site():
            self.converter().convert_for_script(Item("/public.xml"))
        sent = mock_requests.post.call_args[1]["data"]
        self.assertEqual(sent["url"], SITE + "/public.xml")


class RunQAScriptTest(QATestBase):
    def setUp(self):
        super().setUp()
        # a request naming an internal host
        self.root.REQUEST.SERVER_URL = REQUEST_HOST

    def run_script(self, file_url):
        qa_app = Mock(runQAScript=Mock(return_value=["text/html", qa.QAResult("ok")]))
        with patch.object(qa, "get_qa_application", return_value=qa_app):
            qa.run_qa_script(self.envelope, file_url, "42")
        return qa_app.runQAScript.call_args[0][0]

    def test_the_qa_service_fetches_the_file_on_the_site(self):
        with on_site():
            sent = self.run_script(REQUEST_HOST + "/envelope/data.xml")
        self.assertEqual(sent, SITE + "/envelope/data.xml")

    def test_with_http_resources(self):
        self.engine.qa_httpres = True
        with on_site():
            sent = self.run_script("http://127.0.0.1:8123/envelope/data.xml")
        self.assertEqual(sent, "http://cdr.example/envelope/data.xml")

    def test_without_a_site_url_as_before(self):
        with on_site(""):
            sent = self.run_script(REQUEST_HOST + "/envelope/data.xml")
        self.assertEqual(sent, REQUEST_HOST + "/envelope/data.xml")


class AutomaticQATest(unittest.TestCase):
    def workitem(self):
        workitem = Mock(UUID="uuid")
        workitem.getMySelf.return_value = Item("/col/env")
        return workitem

    def test_rabbitmq_requests(self):
        from Products.Reportek import RemoteRabbitMQQAApplication as module

        app = Mock(qarequests="requests")
        app.wk = self.workitem()
        app.get_act_metadata.return_value = {"requests": {}}
        with on_site(), patch.object(module, "queue_msg") as queue_msg:
            module.RemoteRabbitMQQAApplication.do_request(app, "wk")
        self.assertIn('"envelopeUrl": "%s/col/env"' % SITE, queue_msg.call_args[0][0])

    def test_rest_qa_batch(self):
        from Products.Reportek.RemoteRestQaApplication import RemoteRestQaApplication

        app = Mock(app_name="qa")
        app.wk = self.workitem()
        app.makeHTTPRequest.side_effect = RuntimeError("stop")
        with on_site():
            try:
                RemoteRestQaApplication._RemoteRestQaApplication__analyzeDocuments(
                    app, "wk"
                )
            except RuntimeError:
                pass
        self.assertEqual(
            app.makeHTTPRequest.call_args[1]["data"], {"envelopeUrl": SITE + "/col/env"}
        )


class Site(Item):
    """A collection or an envelope, for the services that call it."""

    def __init__(self, path, **attributes):
        super().__init__(path)
        self.__dict__.update(attributes)


class SyncAndPingTest(unittest.TestCase):
    def test_the_forwarder_calls_the_envelope_on_the_site(self):
        from Products.Reportek import EnvelopeInstance as module

        envelope = Site(
            "/col/env",
            get_freq=Mock(return_value=5),
            get_rmq_queue=Mock(return_value="fwd_queue"),
        )
        with on_site(), patch.object(module, "queue_msg") as queue_msg:
            module.EnvelopeInstance._queue_forwarder_message(envelope, "wk", "act")
        message = queue_msg.call_args[0][0]
        self.assertIn(SITE + "/col/env", message)
        self.assertNotIn(REQUEST_HOST, message)
        self.assertEqual(queue_msg.call_args[1], {"queue": "fwd_queue"})
        envelope.get_rmq_queue.assert_called_once_with("act")

    def test_the_sync_of_a_collection(self):
        from Products.Reportek import Collection as module

        collection = Site(
            "/fgases/de", getEngine=Mock(return_value=Mock(col_sync_rmq=True))
        )
        with on_site(), patch.object(module, "queue_msg") as queue_msg:
            module.Collection.notify_sync(collection)
        queue_msg.assert_called_once_with(
            SITE + "/fgases/de", queue="collections_sync"
        )

    def test_the_content_registry_fetches_the_envelope_on_the_site(self):
        from Products.Reportek import Envelope as module
        from Products.Reportek.constants import ENGINE_ID

        pingger = Mock()
        pingger.content_registry_ping.return_value = (True, "ok")
        envelope = Site(
            "/col/env",
            restricted=0,
            _getObjectsForContentRegistry=Mock(
                return_value={"Report Document": [Item("/col/env/a.xml")]}
            ),
        )
        setattr(envelope, ENGINE_ID, Mock(contentRegistryPingger=pingger))
        with on_site():
            module.Envelope.content_registry_ping(envelope)
        uris = pingger.content_registry_ping.call_args[0][0]
        self.assertEqual(uris, [SITE + "/col/env/rdf", SITE + "/col/env/a.xml"])


class RoleSyncTest(unittest.TestCase):
    def view(self, form):
        from types import SimpleNamespace

        from Products.Reportek.constants import ENGINE_ID
        from Products.Reportek.views.manage_roles import ManageRoles

        engine = SimpleNamespace(col_role_sync_rmq=True)
        view = ManageRoles.__new__(ManageRoles)
        view.context = Mock(
            unrestrictedTraverse=Mock(
                side_effect=lambda path, default=None: (
                    engine if path == ENGINE_ID else default
                )
            )
        )
        view.request = dict(form)
        return view

    def collection(self):
        obj = Site("/fgases/de/c1")
        obj.get_local_roles_for_userid = Mock(return_value=["Reporter"])
        obj.manage_setLocalRoles = Mock()
        obj.manage_delLocalRoles = Mock()
        obj.reindexObject = Mock()
        return obj

    def run_view(self, method, form):
        view = self.view(form)
        with on_site(), patch.object(
            type(view), "_collection", return_value=self.collection()
        ), patch.object(type(view), "_check_role"), patch(
            "Products.Reportek.views.manage_roles.notify"
        ), patch(
            "Products.Reportek.views.manage_roles.REPORTEK_DEPLOYMENT", "CDR"
        ), patch(
            "Products.Reportek.views.manage_roles.queue_msg"
        ) as queue_msg:
            getattr(view, method)()
        return view, queue_msg

    def test_assigning_a_role(self):
        view, queue_msg = self.run_view(
            "assign_role",
            {
                "collections": ["fgases/de/c1,"],
                "search_type": "users",
                "username": "alice",
                "role": "Auditor",
            },
        )
        queue_msg.assert_called_once_with(
            SITE + "/fgases/de/c1", queue="collections_sync"
        )
        # the page shows the URL of the request, as before
        (result,) = view.request["op_results"]
        self.assertEqual(result["url"], REQUEST_HOST + "/fgases/de/c1")

    def test_revoking_a_role(self):
        view, queue_msg = self.run_view(
            "revoke_roles",
            {
                "collections": ["fgases/de/c1,"],
                "search_type": "users",
                "username": "alice",
                "role": "Reporter",
                "fgases_de_c1": ["Reporter"],
            },
        )
        queue_msg.assert_called_once_with(
            SITE + "/fgases/de/c1", queue="collections_sync"
        )


class ForwarderCallSitesTest(unittest.TestCase):
    """The places of the workflow that ask the forwarder to go on."""

    def envelope(self):
        from Products.Reportek.constants import ENGINE_ID

        engine = Mock(env_fwd_rmq=True)
        envelope = Mock(status="active", wf_status="forward", REQUEST=Mock())
        envelope.unrestrictedTraverse.return_value = engine
        setattr(envelope, ENGINE_ID, engine)
        activity = envelope.getActivity.return_value
        activity.isDummy.return_value = False
        activity.isStandard.return_value = True
        activity.isAutoPush.return_value = False
        activity.isAutoStart.return_value = True
        activity.get_wf_status.return_value = "forward"
        activity.getId.return_value = "AutomaticQA"
        envelope.wk = Mock(status="inactive", activity_id="AutomaticQA")
        envelope.wk.id = "wk"
        return envelope

    def test_handling_a_workitem(self):
        from Products.Reportek.EnvelopeInstance import EnvelopeInstance

        envelope = self.envelope()
        envelope.isActiveOrRunning.return_value = True
        EnvelopeInstance.handleWorkitem(envelope, "wk")
        envelope._queue_forwarder_message.assert_called_once_with("wk", "AutomaticQA")

    def test_creating_a_workitem(self):
        from Products.Reportek.EnvelopeInstance import EnvelopeInstance

        envelope = self.envelope()
        EnvelopeInstance.manageWorkitemCreation(envelope, "wk")
        envelope._queue_forwarder_message.assert_called_once_with("wk", "AutomaticQA")

    def test_forwarding_the_state(self):
        from Products.Reportek.EnvelopeInstance import EnvelopeInstance

        envelope = self.envelope()
        envelope.wk.status = "active"
        envelope.wk.workitems_to = []
        envelope.getListOfWorkitems.return_value = [envelope.wk]
        EnvelopeInstance.forwardState(envelope)
        envelope._queue_forwarder_message.assert_called_once_with("wk", "AutomaticQA")


class DocumentsForRemoteServiceTest(QATestBase):
    def test_the_xml_files_and_the_envelope_on_the_site(self):
        from Products.Reportek.constants import CONTENT_TYPE_XML

        self.doc.content_type = CONTENT_TYPE_XML
        self.envelope.dataflow_uris = ["http://obligation/1"]
        self.envelope.getEngine = Mock(return_value=self.engine)
        self.envelope.getDataflowMappingsContainer = Mock(return_value=self.mappings)
        with on_site():
            found = self.envelope.getDocumentsForRemoteService()
        # (once for each of its schema locations, as before)
        self.assertEqual(set(found["schema.xsd"]), {SITE + "/envelope/data.xml"})
        self.assertEqual(found["http://obligation/1"], [SITE + "/envelope/xml"])
