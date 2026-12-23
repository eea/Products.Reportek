"""The workflow graph of a process: the graphviz source made from its
activities and transitions, and the pages that show it (the converter is
replaced, nothing is sent)."""

from unittest.mock import Mock, patch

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
        post.return_value = Mock(status_code=500)
        out = self.proc.workflow_graph(None, Mock())
        self.assertTrue(out.startswith(b"\x89PNG"))

    @patch("Products.Reportek.process.requests.post")
    def test_graph_help(self, post):
        post.return_value = Mock(status_code=200, content=b"help")
        response = Mock()
        self.assertEqual(b"help", self.proc.workflow_graph_help(None, response))
        self.assertIn(b"digraph", post.call_args[1]["files"]["file"])
        response.setHeader.assert_called_once_with("Content-Type", "image/png")
        post.return_value = Mock(status_code=500)
        self.assertTrue(
            self.proc.workflow_graph_help(None, response).startswith(b"\x89PNG")
        )
