import time
import zipfile
from io import BytesIO
from unittest.mock import Mock, call, patch

import transaction
from plone.protect.interfaces import IDisableCSRFProtection
from zope.interface import alsoProvides

from Products.Reportek import Document, blob, constants
from Products.Reportek.Converters import Converters

from .common import BaseTest, BaseUnitTest, ConfigureReportek
from .utils import (
    MockDatabase,
    break_document_data_file,
    create_envelope,
    create_fake_root,
    create_upload_file,
    makerequest,
)


def create_document_with_data(data, compression="no"):
    doc = Document.Document("testdoc", "Document for Test")
    doc.data_file._toCompress = compression
    with patch.object(
        doc, "getWorkitemsActiveForMe", Mock(return_value=[]), create=True
    ):
        doc.manage_file_upload(create_upload_file(data))
    return doc


def doc_data(doc):
    with doc.data_file.open() as data_file_handle:
        return data_file_handle.read()


class FileStorageTest(BaseTest):
    def test_manage_file_upload(self):
        data = b"hello world, file for test!"
        doc = Document.Document("testdoc", "Document for Test")
        doc.getWorkitemsActiveForMe = Mock(return_value=[])
        doc.manage_file_upload(create_upload_file(data))
        self.assertEqual(doc_data(doc), data)

    def test_manage_file_upload_as_string(self):
        data = b"hello world, file for test!"
        doc = Document.Document("testdoc", "Document for Test")
        doc.getWorkitemsActiveForMe = Mock(return_value=[])
        doc.manage_file_upload(data)
        self.assertEqual(doc_data(doc), data)

    def test_upload_new_version(self):
        data_1 = b"the data, version one"
        data_2 = b"the data, version two"
        doc = Document.Document("testdoc", "Document for Test")
        doc.getWorkitemsActiveForMe = Mock(return_value=[])
        doc.manage_file_upload(data_1)
        doc.manage_file_upload(data_2)
        self.assertEqual(doc_data(doc), data_2)

    def test_upload_during_create(self):
        data = b"hello world, file for test!"

        root = create_fake_root()
        root.getWorkitemsActiveForMe = Mock(return_value=[])
        root.REQUEST = BaseTest.create_mock_request()
        root.REQUEST.physicalPathToVirtualPath = lambda x: x

        doc_id = Document.manage_addDocument(root, file=create_upload_file(data))
        self.assertEqual(doc_id, "testfile.txt")
        doc = root[doc_id]

        request = BaseTest.create_mock_request()
        request.RESPONSE.setHeader = Mock()
        body = doc.index_html(request, request.RESPONSE)
        self.assertEqual(b"".join(body), data)
        self.assertNotIn(
            call("content-encoding", "gzip"),
            request.RESPONSE.setHeader.call_args_list,
        )

    def test_get_AE_gzip(self):
        data = b"hello world, file for test!"

        root = create_fake_root()
        root.getWorkitemsActiveForMe = Mock(return_value=[])
        root.REQUEST = BaseTest.create_mock_request()
        root.REQUEST.physicalPathToVirtualPath = lambda x: x

        doc_id = Document.manage_addDocument(root, file=create_upload_file(data))
        self.assertEqual(doc_id, "testfile.txt")
        doc = root[doc_id]
        compressed_size = doc.compressed_size()[0]

        request = BaseTest.create_mock_request()
        request.getHeader = Mock(return_value="gzip,bla")
        request.RESPONSE.setHeader = Mock()
        body = doc.index_html(request, request.RESPONSE)
        self.assertEqual(len(b"".join(body)), compressed_size)
        self.assertTrue(request.RESPONSE.setHeader.called)
        self.assertIn(
            call("content-encoding", "gzip"),
            request.RESPONSE.setHeader.call_args_list,
        )

    def test_get_zip_info(self):
        root = create_fake_root()
        root.REQUEST = BaseTest.create_mock_request()
        envelope = create_envelope(root)

        zip_data = BytesIO()
        mock_zip = zipfile.ZipFile(zip_data, "w")
        mock_zip.writestr("f1.txt", b"hello one")
        mock_zip.writestr("f2.txt", b"hello two file")
        mock_zip.close()

        upload_file = create_upload_file(zip_data.getvalue(), "f.zip")

        doc_id = Document.manage_addDocument(envelope, file=upload_file)
        doc = envelope[doc_id]

        self.assertEqual(envelope.getZipInfo(doc), ["f1.txt", "f2.txt"])

    def test_get_size(self):
        # rawsize and get_size are used in some old dtml
        data = b"hello world, file for test!"
        doc = create_document_with_data(data)
        self.assertEqual(doc.get_size(), len(data))
        self.assertEqual(doc.rawsize(), len(data))

    def test_compress_auto(self):
        data = b"hello world, file for test!"
        doc = create_document_with_data(data, compression="auto")
        # rawsize must be the uncompressed size.
        self.assertEqual(doc.rawsize(), len(data))
        self.assertTrue(doc.is_compressed())
        compressed_size = doc.compressed_size()[0]
        self.assertTrue(compressed_size > 0)
        # being such a small file the compressed version will be bigger.
        # don't compare sizes.
        self.assertTrue(compressed_size != doc.rawsize())
        # test fetching the data back
        with doc.data_file.open("rb") as f:
            read_data = f.read()
        self.assertTrue(read_data == data)

    def test_compress_auto_not(self):
        from Products.Reportek.blob import FileContainer

        data = b"hello world, file for test!"
        FileContainer.COMP_TYPES.discard("text/plain")
        doc = create_document_with_data(data, compression="auto")
        FileContainer.COMP_TYPES.add("text/plain")

        # rawsize must be the uncompressed size.
        self.assertEqual(doc.rawsize(), len(data))
        self.assertFalse(doc.is_compressed())

    def test_compress_yes(self):
        from Products.Reportek.blob import FileContainer

        data = b"hello world, file for test!"
        FileContainer.COMP_TYPES.discard("text/plain")
        doc = create_document_with_data(data, compression="yes")
        FileContainer.COMP_TYPES.add("text/plain")

        # rawsize must be the uncompressed size.
        self.assertEqual(doc.rawsize(), len(data))
        self.assertTrue(doc.is_compressed())
        compressed_size = doc.compressed_size()[0]
        self.assertTrue(compressed_size > 0)
        self.assertTrue(compressed_size != doc.rawsize())

    def test_a_rewrite_that_is_not_compressed_is_read_as_is(self):
        data_1 = b"the data, version one"
        data_2 = b"the data, version two"
        doc = create_document_with_data(data_1, compression="yes")
        self.assertTrue(doc.is_compressed())
        doc.data_file._toCompress = "no"
        doc.manage_file_upload(create_upload_file(data_2))
        self.assertFalse(doc.is_compressed())
        self.assertEqual(doc_data(doc), data_2)

    def test_compress_keep_compressed(self):
        data = b"hello world, file for test!"
        doc = create_document_with_data(data, compression="auto")
        # rawsize must be the uncompressed size.
        self.assertEqual(doc.rawsize(), len(data))
        self.assertTrue(doc.is_compressed())
        compressed_size = doc.compressed_size()[0]
        self.assertTrue(compressed_size > 0)
        # being such a small file the compressed version will be bigger.
        # don't compare sizes.
        self.assertTrue(compressed_size != doc.rawsize())
        # test fetching the data back
        with doc.data_file.open("rb", skip_decompress=True) as f:
            read_data = f.read()
        self.assertTrue(len(read_data) == compressed_size)


class DataFileApiTest(BaseUnitTest):
    def tearDown(self):
        transaction.abort()

    def test_read_uncommitted_file_data_error(self):
        from Products.Reportek.Document import StorageError

        data = b"hello world, file for test!"

        doc = create_document_with_data(data)

        break_document_data_file(doc)
        self.assertRaises(StorageError, doc.data_file.open)

    def test_read_committed_file_data_error(self):
        from Products.Reportek.Document import StorageError

        data = b"hello world, file for test!"

        zodb = MockDatabase()
        self.addCleanup(zodb.cleanup)

        doc = create_document_with_data(data)
        zodb.root["root_ob"] = doc
        transaction.commit()

        break_document_data_file(doc)
        self.assertRaises(StorageError, doc.data_file.open)

    def test_read_file_data(self):
        data = b"hello world, file for test!"
        doc = create_document_with_data(data)

        with doc.data_file.open() as data_file:
            self.assertEqual(data_file.read(), data)

            # rewind the file, see if we can still read data
            data_file.seek(0)
            self.assertEqual(data_file.read(), data)

            # read in chunks
            data_file.seek(0)
            self.assertEqual(data_file.read(1), data[0:1])

    def test_read_file_data_as_context_manager(self):
        data = b"hello world, file for test!"
        doc = create_document_with_data(data)

        data_file = doc.data_file.open()
        with data_file:
            self.assertEqual(data_file.read(), data)

        # I/O operation on closed file
        self.assertRaises(ValueError, data_file.read)

    def test_default_file_metadata(self):
        t0 = time.time()
        doc = Document.Document("testdoc", "Document for Test")
        t1 = time.time()
        self.assertTrue(int(t0) <= int(doc.data_file.mtime) <= int(t1))
        self.assertEqual(doc.data_file.size, 0)

    def test_get_file_metadata(self):
        data = b"hello world, file for test!"
        t0 = time.time()
        doc = create_document_with_data(data)
        t1 = time.time()
        self.assertTrue(int(t0) <= int(doc.data_file.mtime) <= int(t1))
        self.assertEqual(doc.data_file.size, len(data))

    def test_save_file_data(self):
        doc = create_document_with_data("some data")
        with doc.data_file.open("wb") as data_file_handle:
            data_file_handle.write(b"the new ")
            data_file_handle.write(b"file version")
        self.assertEqual(doc_data(doc), b"the new file version")

    def test_open_with_invalid_argument(self):
        doc = create_document_with_data("some data")
        self.assertRaises(ValueError, doc.data_file.open, "x")


def download_envelope_zip(envelope):
    """call Envelope.envelope_zip using patched security managers"""
    envelope_patch = patch("Products.Reportek.Envelope.getSecurityManager")
    zip_patch = patch("Products.Reportek.zip_content.getSecurityManager")
    with envelope_patch as envelope_get_security:
        with zip_patch as zip_get_security:
            checkPermission = Mock(return_value=True)
            envelope_get_security.return_value = Mock(return_value=checkPermission)
            zip_get_security.return_value = Mock(return_value=checkPermission)
            REQUEST = envelope.REQUEST
            REQUEST.method = "POST"
            return envelope.envelope_zip(REQUEST, REQUEST.RESPONSE)


class ZipDownloadTest(BaseTest, ConfigureReportek):
    def afterSetUp(self):
        super(ZipDownloadTest, self).afterSetUp()
        self.createStandardDependencies()
        self.app._setObject("Converters", Converters())
        self.createStandardCollection()
        self.envelope = self.createStandardEnvelope()
        safe_html = Mock(convert=Mock(text="feedbacktext"))
        getattr(self.app.Converters, constants.CONVERTERS_ID).__getitem__ = Mock(
            return_value=safe_html
        )

    def mock_request(self):
        request = BaseTest.create_mock_request()
        self.root = makerequest(self._plain_root, BytesIO())
        request = self.root.REQUEST
        request["AUTHENTICATED_USER"] = Mock()
        response = request.RESPONSE
        response._data = BytesIO()
        response.write = response._data.write
        return request

    def download_zip(self, envelope):
        self._stdout.truncate(0)
        self._stdout.seek(0)
        envelope.REQUEST = self.app.REQUEST
        from AccessControl import getSecurityManager

        self.login()
        user = getSecurityManager().getUser()
        envelope.REQUEST["AUTHENTICATED_USER"] = user
        alsoProvides(envelope.REQUEST, IDisableCSRFProtection)
        rv = download_envelope_zip(envelope)
        response = envelope.REQUEST.RESPONSE

        if rv and hasattr(rv, "__iter__"):
            for chunk in rv:
                response.write(chunk)
            if hasattr(rv, "close"):
                rv.close()
            rv = ""

        if not rv:
            if hasattr(response, "stdout"):
                data = response.stdout.getvalue()
            else:
                data = self._stdout.getvalue()

            # ZIP files start with PK\x03\x04
            zip_start = data.find(b"PK\x03\x04")
            if zip_start != -1:
                return zipfile.ZipFile(BytesIO(data[zip_start:]))
            return zipfile.ZipFile(BytesIO(data))
        return zipfile.ZipFile(rv)

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_one_document(self, mock_commit):
        data = b"hello world, file for test!"
        file_1 = create_upload_file(data)
        Document.manage_addDocument(self.envelope, file=file_1)
        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download:
            self.assertEqual(zip_download.read("testfile.txt"), data)

    @patch("Products.Reportek.Envelope.ZIP_CACHE_THRESHOLD", -1)
    @patch("Products.Reportek.Envelope.transaction.commit")
    @patch("Products.Reportek.Envelope.ZipStream")
    def test_cache_hit_on_2nd_download(self, mock_ZipStream, mock_commit):
        import zipstream

        mock_ZipStream.side_effect = zipstream.ZipStream

        file_1 = create_upload_file(b"data one")
        Document.manage_addDocument(self.envelope, file=file_1)

        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download_1:
            self.assertEqual(zip_download_1.read("testfile.txt"), b"data one")
            self.assertEqual(mock_ZipStream.call_count, 1)

        with self.download_zip(self.envelope) as zip_download_2:
            self.assertEqual(zip_download_2.read("testfile.txt"), b"data one")
            self.assertEqual(mock_ZipStream.call_count, 1)

    @patch("Products.Reportek.Envelope.ZIP_CACHE_THRESHOLD", -1)
    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_cache_invalidation_on_release(self, mock_commit):
        # zip cache is invalidated when the envelope is released (in case the
        # envelope had previously been released, unreleased and modified).

        file_1 = create_upload_file(b"data one")
        doc_id = Document.manage_addDocument(self.envelope, file=file_1)
        doc = self.envelope[doc_id]
        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download:
            self.assertEqual(zip_download.read("testfile.txt"), b"data one")

        self.envelope.absolute_url = Mock(return_value="url")
        self.envelope.unrelease_envelope()
        doc.manage_file_upload(create_upload_file(b"data two"))
        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download:
            self.assertEqual(zip_download.read("testfile.txt"), b"data two")

    @patch("Products.Reportek.Envelope.ZIP_CACHE_THRESHOLD", -1)
    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_cache_invalidation_on_feedback(self, mock_commit):
        self.root.getEngine = Mock()

        file_1 = create_upload_file(b"data one")
        Document.manage_addDocument(self.envelope, file=file_1)
        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download:
            pass

        self.envelope.manage_addFeedback(title="good work")

        with self.download_zip(self.envelope) as zip_download:
            self.assertTrue(b"good work" in zip_download.read("feedbacks.html"))

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_feedback_content(self, mock_commit):
        self.root.getEngine = Mock()
        self.envelope.manage_addFeedback("feedback", title="good work")
        feedback = self.envelope["feedback"]

        data = b"asdfqwer"
        feedback.manage_uploadFeedback(create_upload_file(data, "opinion.txt"))

        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download:
            self.assertEqual(zip_download.read("opinion.txt"), data)

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_large_feedback_content(self, mock_commit):
        self.root.getEngine = Mock()
        self.envelope.manage_addFeedback("feedback", title="good work")
        feedback = self.envelope["feedback"]

        data = ("asdfqwer1234567 " * 64) * 1024  # 1MB
        feedback.manage_uploadFeedback(create_upload_file(data, "opinion.txt"))

        self.envelope.release_envelope()

        with self.download_zip(self.envelope) as zip_download:
            self.assertEqual(zip_download.read("opinion.txt"), data.encode("utf-8"))

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_missing_document_datafile(self, mock_commit):
        file_1 = create_upload_file(b"asdf")
        doc_id = Document.manage_addDocument(self.envelope, file=file_1)
        doc = self.envelope[doc_id]
        self.envelope.release_envelope()
        break_document_data_file(doc)

        self.assertRaises(ValueError, download_envelope_zip, self.envelope)

    @patch("Products.Reportek.Envelope.transaction.commit")
    def test_unauthorized(self, mock_commit):
        from AccessControl import Unauthorized

        self.envelope.release_envelope()
        self.envelope.canViewContent = Mock(return_value=False)
        self.assertRaises(Unauthorized, download_envelope_zip, self.envelope)

    def test_zip_name_encoding(self):
        from Products.Reportek.zip_content import encode_zip_name

        data = [
            ("a", "x", "a-x"),
            ("a/b/ccc.dd", "x", "a%2Fb%2Fccc.dd-x"),
            ("ab%cd", "x", "ab%25cd-x"),
            ("a", "yz", "a-yz"),
        ]

        for orig_path, flags, expected in data:
            self.assertEqual(encode_zip_name(orig_path, flags), expected)


class DocumentInterfaceTest(BaseUnitTest):
    def test_a_document_provides_IDocument(self):
        # the subscribers, indexers and caching rules of documents are
        # registered for IDocument
        from Products.Reportek.interfaces import IDocument

        self.assertTrue(IDocument.implementedBy(Document.Document))


class FileContainerTest(BaseUnitTest):
    def test_default_attributes(self):
        t0 = int(time.time())
        ob = blob.FileContainer()
        t1 = int(time.time())
        self.assertEqual(ob.size, 0)
        self.assertEqual(ob.content_type, "application/octet-stream")
        self.assertTrue(t0 <= int(ob.mtime) <= t1)

    def test_default_content(self):
        ob = blob.FileContainer()
        with ob.open() as f:
            self.assertEqual(f.read(), b"")

    def test_compression_ok(self):
        blob.FileContainer(compress="auto")


class OfsBlobFileTest(BaseUnitTest):
    def test_create_file(self):
        from OFS.Folder import Folder

        from Products.Reportek.blob import add_OfsBlobFile

        folder = Folder()
        myfile = add_OfsBlobFile(folder, "myfile")

        self.assertEqual(myfile.getId(), "myfile")
        self.assertEqual(myfile.__name__, "myfile")

        self.assertEqual(list(folder), ["myfile"])
        self.assertEqual(list(folder.values()), [myfile])
        self.assertEqual(myfile.meta_type, "File (Blob)")

    def test_save_and_read_content(self):
        from Products.Reportek.blob import OfsBlobFile

        content = b"hello blobby world!\n"
        myfile = OfsBlobFile()

        with myfile.data_file.open("wb") as f:
            f.write(content)

        with myfile.data_file.open() as f:
            self.assertEqual(f.read(), content)

    def test_save_content_at_creation(self):
        from OFS.Folder import Folder

        from Products.Reportek.blob import add_OfsBlobFile

        content = b"hello blobby world!\n"

        folder = Folder()
        myfile = add_OfsBlobFile(folder, "myfile", BytesIO(content))

        with myfile.data_file.open() as f:
            self.assertEqual(f.read(), content)

    def test_download_content(self):
        from Products.Reportek.blob import OfsBlobFile

        from .utils import publish_view

        content = b"hello blobby world!\n"
        myfile = OfsBlobFile("myfile")

        with myfile.data_file.open("wb") as f:
            f.write(content)
        myfile.data_file.content_type = "image/jpeg"

        response = publish_view(myfile, wsgi=True)
        self.assertEqual(b"".join(response.body), content)
        self.assertEqual(response.getHeader("Content-Type"), "image/jpeg")
        self.assertEqual(response.getHeader("Content-Length"), str(len(content)))

    def test_update_content(self):
        from Products.Reportek.blob import OfsBlobFile

        content = b"hello blobby world!\n"
        myfile = OfsBlobFile("myfile")

        upload_file = BytesIO(content)
        upload_file.headers = {"Content-Type": "text/plain"}
        myfile.manage_edit(Mock(form={"file": upload_file}), Mock())

        with myfile.data_file.open() as f:
            self.assertEqual(f.read(), content)
        self.assertEqual(myfile.data_file.content_type, "text/plain")

    def test_update_content_type(self):
        from Products.Reportek.blob import OfsBlobFile

        myfile = OfsBlobFile("myfile")

        myfile.manage_edit(Mock(form={"content_type": "image/png"}), Mock())

        self.assertEqual(myfile.data_file.content_type, "image/png")

    # TODO test download content type header
