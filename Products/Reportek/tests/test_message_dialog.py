"""The message dialog of a collection and of the engine, as a request
publishes it: it shows, and its OK goes only to a page of the site."""

import re

from ZPublisher.mapply import mapply

from Products.Reportek import constants

from .common import BaseTest


class MessageDialogTest(BaseTest):
    def afterSetUp(self):
        super().afterSetUp()
        self.createStandardDependencies()
        self.createStandardCollection()
        self.engine = getattr(self.app, constants.ENGINE_ID)

    def publish(self, obj, **form):
        request = self.app.REQUEST
        request.form.update(form)
        request["PARENTS"] = [self.app]
        published = request.traverse("/%s/messageDialog" % obj.absolute_url(1))
        return mapply(published, (), request)

    def form_action(self, page):
        form = re.search(r'<form[^>]*name="frmMessage"[^>]*>', page).group(0)
        return re.search(r'action="([^"]*)"', form).group(1)

    def test_the_dialog_shows(self):
        for obj in (self.app.collection, self.engine):
            with self.subTest(obj=obj.getId()):
                page = self.publish(obj, message="Saved.")
                self.assertIn("Saved.", page)

    def test_its_ok_stays_on_the_site(self):
        for obj in (self.app.collection, self.engine):
            for action in ("javascript:alert(1)", "//elsewhere.example/x"):
                with self.subTest(obj=obj.getId(), action=action):
                    page = self.publish(obj, message="m", action=action)
                    self.assertEqual(self.form_action(page), obj.absolute_url())
            with self.subTest(obj=obj.getId(), action="on the site"):
                url = self.app.collection.absolute_url()
                page = self.publish(obj, message="m", action=url)
                self.assertEqual(self.form_action(page), url)

    def test_the_engine_passes_the_hidden_fields(self):
        page = self.engine.messageDialog(
            message="m", params=[{"name": "id", "value": "x"}]
        )
        self.assertRegex(page, r'<input type="hidden"\s+name="id"\s+value="x"')
