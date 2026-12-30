"""The workflow graph of a process: the graphviz source made from its
activities and transitions, and the pages that show it (the converter is
replaced, but for one test that sends a graph to the test stack's converter,
when there is one)."""

import base64
from unittest.mock import Mock, patch

import requests
from OFS.Folder import Folder
from OFS.SimpleItem import SimpleItem

from Products.Reportek import constants
from Products.Reportek.Converters import Converters
from Products.Reportek.process import process_to_dot

from .common import BaseTest


def item(id):
    ob = SimpleItem()
    ob.id = id
    return ob


class ProcessGraphTest(BaseTest):
    def afterSetUp(self):
        super().afterSetUp()
        wf = self.app.WorkflowEngine
        wf.manage_addProcess("p", BeginEnd=1)
        self.proc = proc = wf.p
        self.app._setObject(constants.CONVERTERS_ID, Converters())
        apps = Folder(constants.APPLICATIONS_FOLDER_ID)
        self.app._setObject(apps.id, apps)
        apps = self.app._getOb(apps.id)
        apps._setObject("Common", Folder("Common"))
        apps.Common._setObject("Draft", item("Draft"))  # mapped by path
        self.app._setObject("Templates", Folder("Templates"))
        self.app.Templates._setObject("Release", item("Release"))
        wf.addApplication("ReleaseApp", "Templates/Release")
        wf.addApplication("GoneApp", "Templates/Gone")
        proc.addActivity("Draft")
        proc.addActivity("ReleaseEnvelopeStep", application="ReleaseApp")
        proc.addActivity("Check", application="GoneApp")
        proc.addTransition("t1", "Begin", "Draft")
        proc.addTransition("t2", "Draft", "ReleaseEnvelopeStep")
        proc.addTransition(
            "t3",
            "ReleaseEnvelopeStep",
            "Check",
            condition="python:here.isReleased()",
        )
        proc.addTransition("t4", "Check", "End", condition="here.isOK()")
        proc.addTransition("t5", "Check", "Draft", condition="here.isNotOK()")

    def test_dot(self):
        graph = process_to_dot(self.proc)
        dot, shorts = graph["dot"], graph["shorts"]
        self.assertTrue(dot.startswith('digraph "p workflow"{'))
        self.assertTrue(dot.rstrip().endswith("}"))
        # short names: long ids get an acronym, conditions cond1, cond2...
        self.assertEqual("RES", shorts["ReleaseEnvelopeStep"])
        self.assertEqual(
            {"cond1", "cond2", "cond3"},
            {shorts[c] for c in ("here.isReleased()", "here.isOK()", "here.isNotOK()")},
        )
        self.assertNotIn("-", shorts)
        self.assertIn("node [shape = doublecircle]; Begin;", dot)
        self.assertIn("node [shape = doubleoctagon]; End;", dot)
        self.assertIn("Draft -> RES;", dot)
        self.assertIn('RES -> Check [ label = "cond1" fontsize="40.0"]', dot)
        self.assertIn('[ labeltooltip = "python:here.isReleased()"]', dot)
        self.assertIn("p/t3/manage_workspace", dot)

    def test_dot_colours_the_mapping(self):
        dot = process_to_dot(self.proc)["dot"]

        def node(act):
            start = dot.index(f" {act} [shape=none")
            return dot[start : dot.index("</TABLE>", start)]

        self.assertIn('BGCOLOR="green"', node("Draft"))
        self.assertIn(">AUTO<", node("Draft"))
        self.assertIn('BGCOLOR="orange"', node("RES"))
        self.assertIn(">MAN<", node("RES"))
        self.assertIn("Manually mapped to  Templates/Release", node("RES"))
        self.assertIn('BGCOLOR="red"', node("Check"))
        self.assertIn(">MISS<", node("Check"))
        self.assertIn("Not mapped to any application", node("End"))
        self.assertIn('BGCOLOR="lightblue"', node("Begin"))
        self.assertIn('BGCOLOR="pink"', node("End"))

    def test_a_condition_with_quotes_is_escaped(self):
        condition = r'python:here.s == "a\b"'
        self.proc.addTransition("t6", "Draft", "Check", condition=condition)
        dot = process_to_dot(self.proc)["dot"]
        self.assertIn(r'[ labeltooltip = "python:here.s == \"a\\b\""]', dot)

    def test_ids_that_are_not_graph_ids_are_quoted(self):
        self.proc.addActivity("check-2.b")
        self.proc.addActivity("automatic_quality_check")  # no capitals
        self.proc.addTransition("t6", "Check", "check-2.b")
        self.proc.addTransition("t7", "check-2.b", "automatic_quality_check")
        graph = process_to_dot(self.proc)
        dot = graph["dot"]
        self.assertIn('Check -> "check-2.b";', dot)
        self.assertIn('"check-2.b" -> "";', dot)
        self.assertIn(' "check-2.b" [ tooltip = "check-2.b",', dot)
        # the legend keeps the plain short names
        self.assertEqual("", graph["shorts"]["automatic_quality_check"])
        # an empty label is not one graphviz takes: a blank one instead
        self.assertNotIn('<FONT POINT-SIZE="50.0"></FONT>', dot)
        self.assertIn('<FONT POINT-SIZE="50.0"> </FONT>', dot)

    def test_the_process_id_is_quoted(self):
        self.app.WorkflowEngine.manage_addProcess('wf "q"', BeginEnd=1)
        dot = process_to_dot(self.app.WorkflowEngine['wf "q"'])["dot"]
        self.assertTrue(dot.startswith('digraph "wf \\"q\\" workflow"{'))

    def test_a_process_without_begin_and_end_has_no_such_nodes(self):
        self.app.WorkflowEngine.manage_addProcess("bare")
        dot = process_to_dot(self.app.WorkflowEngine.bare)["dot"]
        self.assertNotIn("doublecircle", dot)
        self.assertNotIn("doubleoctagon", dot)

    def test_the_label_text_is_html_escaped(self):
        self.app.WorkflowEngine.addApplication("OddApp", "Templates/a&b")
        self.proc.addActivity("Odd", application="OddApp")
        dot = process_to_dot(self.proc)["dot"]
        self.assertIn("Templates/a&amp;b", dot)
        self.assertNotIn("Templates/a&b", dot)

    def test_a_graph_with_odd_names_is_valid(self):
        """Sent to the real converter, when the test stack has one."""
        self.proc.addActivity("check-2.b")
        self.proc.addActivity("automatic_quality_check")
        self.proc.addTransition(
            "t6", "Check", "check-2.b", condition='python:here.s == "a"'
        )
        self.proc.addTransition("t7", "check-2.b", "automatic_quality_check")
        dot = process_to_dot(self.proc)["dot"]
        url = self.app.Converters.get_local_http_converters_url()
        try:
            resp = requests.post(
                url + "convert/graphviz_svg", files={"file": dot}, timeout=30
            )
        except requests.RequestException:
            self.skipTest("no converter")
        self.assertEqual(resp.status_code, 200, resp.text[:300])

    def test_legend(self):
        legend = self.proc.workflow_graph_legend()
        names = [i["short_name"] for i in legend]
        self.assertEqual(sorted(names), names)
        self.assertIn({"short_name": "RES", "long_name": "ReleaseEnvelopeStep"}, legend)

    @patch("Products.Reportek.process.requests.post")
    def test_graph(self, post):
        post.return_value = Mock(status_code=200, content=b"image")
        response = Mock()
        self.assertEqual(b"image", self.proc.workflow_graph(None, response))
        url = post.call_args[0][0]
        self.assertTrue(url.endswith("/convert/graphviz"))
        sent = post.call_args[1]["files"]["file"]
        self.assertTrue(sent.startswith('digraph "p workflow"'))
        response.setHeader.assert_called_with("Content-Type", "image/png")

        self.proc.workflow_graph(None, response, output="svg")
        self.assertTrue(post.call_args[0][0].endswith("/convert/graphviz_svg"))
        response.setHeader.assert_called_with("Content-Type", "image/svg+xml")

    @patch("Products.Reportek.process.requests.post")
    def test_graph_error_image(self, post):
        post.return_value = Mock(status_code=500, content=b"", text="")
        out = self.proc.workflow_graph(None, Mock())
        self.assertTrue(out.startswith(b"\x89PNG"))

    @patch("Products.Reportek.process.requests.post")
    def test_an_svg_graph_that_fails_is_the_error_image(self, post):
        # the converter sends graphviz's error base64 encoded
        error = base64.b64encode(b"Error: syntax error in line 3")
        post.return_value = Mock(status_code=500, content=error, text=error.decode())
        response = Mock()
        with patch("Products.Reportek.process.logger") as logger:
            out = self.proc.workflow_graph(None, response, output="svg")
        # why it failed, as the converter says
        warning = str(logger.warning.call_args)
        self.assertIn("500", warning)
        self.assertIn("Error: syntax error in line 3", warning)
        self.assertTrue(out.startswith(b"\x89PNG"))
        response.setHeader.assert_called_with("Content-Type", "image/png")

    @patch("Products.Reportek.process.requests.post")
    def test_an_unreachable_converter_gives_the_error_image(self, post):
        post.side_effect = requests.ConnectionError("refused")
        for output in ("png", "svg"):
            response = Mock()
            with patch("Products.Reportek.process.logger") as logger:
                out = self.proc.workflow_graph(None, response, output=output)
            self.assertTrue(out.startswith(b"\x89PNG"))
            response.setHeader.assert_called_with("Content-Type", "image/png")
            self.assertIn("refused", str(logger.warning.call_args))
        response = Mock()
        out = self.proc.workflow_graph_help(None, response)
        self.assertTrue(out.startswith(b"\x89PNG"))
        response.setHeader.assert_called_with("Content-Type", "image/png")

    @patch("Products.Reportek.process.requests.post")
    def test_an_answer_that_is_not_base64_is_logged_as_it_is(self, post):
        post.return_value = Mock(
            status_code=502, content=b"Bad Gateway!", text="Bad Gateway!"
        )
        with patch("Products.Reportek.process.logger") as logger:
            self.proc.workflow_graph(None, Mock(), output="svg")
        self.assertIn("Bad Gateway!", str(logger.warning.call_args))

    @patch("Products.Reportek.process.requests.post")
    def test_the_converter_is_not_waited_for_forever(self, post):
        post.return_value = Mock(status_code=200, content=b"image")
        self.proc.workflow_graph(None, Mock())
        self.assertTrue(post.call_args[1]["timeout"])
        self.proc.workflow_graph_help(None, Mock())
        self.assertTrue(post.call_args[1]["timeout"])

    @patch("Products.Reportek.process.requests.post")
    def test_graph_help(self, post):
        post.return_value = Mock(status_code=200, content=b"help")
        response = Mock()
        self.assertEqual(b"help", self.proc.workflow_graph_help(None, response))
        self.assertIn(b"digraph", post.call_args[1]["files"]["file"])
        response.setHeader.assert_called_once_with("Content-Type", "image/png")
        post.return_value = Mock(status_code=500, content=b"", text="")
        self.assertTrue(
            self.proc.workflow_graph_help(None, response).startswith(b"\x89PNG")
        )
