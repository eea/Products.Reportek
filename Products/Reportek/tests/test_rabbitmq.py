"""The RabbitMQ client: the connector, the connection helpers and the
transaction-aware sending of messages. pika is replaced, nothing connects."""

import unittest
from unittest.mock import Mock, patch

import transaction

from Products.Reportek import rabbitmq


@patch("Products.Reportek.rabbitmq.pika")
class RabbitMQConnectorTest(unittest.TestCase):
    def connector(self):
        return rabbitmq.RabbitMQConnector("mq", 5672, "user", "secret")

    def test_open_and_close(self, pika):
        rb = self.connector()
        pika.PlainCredentials.assert_called_once_with("user", "secret")
        rb.open_connection()
        pika.ConnectionParameters.assert_called_once_with(
            host="mq",
            port=5672,
            credentials=pika.PlainCredentials.return_value,
            heartbeat=0,
        )
        connection = pika.BlockingConnection.return_value
        self.assertIs(connection.channel.return_value, rb.get_channel())
        rb.close_connection()
        connection.close.assert_called_once_with()
        self.assertIsNone(rb.get_channel())

    def test_open_fails_quietly(self, pika):
        pika.BlockingConnection.side_effect = OSError("refused")
        rb = self.connector()
        with patch.object(rabbitmq, "logger") as logger:
            rb.open_connection()
        self.assertIn("FAILED", logger.exception.call_args[0][0])
        self.assertIsNone(rb.get_channel())

    def test_close_fails_quietly(self, pika):
        rb = self.connector()  # never opened: nothing to close
        with patch.object(rabbitmq, "logger") as logger:
            rb.close_connection()
        self.assertIn("DISCONNECTING", logger.exception.call_args[0][0])

    def test_queues(self, pika):
        rb = self.connector()
        rb.open_connection()
        channel = rb.get_channel()
        channel.queue_declare.return_value.method.message_count = 0
        self.assertTrue(rb.is_queue_empty("q"))
        channel.queue_declare.assert_called_with(queue="q", passive=True)
        channel.queue_declare.return_value.method.message_count = 2
        self.assertFalse(rb.is_queue_empty("q"))
        rb.declare_queue("q")
        channel.queue_declare.assert_called_with(
            queue="q", durable=True, exclusive=False, auto_delete=False
        )
        self.assertIs(channel.basic_get.return_value, rb.get_message("q"))
        channel.basic_get.assert_called_once_with(queue="q", auto_ack=False)

    def test_send_text_and_bytes(self, pika):
        rb = self.connector()
        rb.open_connection()
        channel = rb.get_channel()
        rb.send_message("q", "café")
        pika.BasicProperties.assert_called_with(
            delivery_mode=2, content_encoding="utf-8"
        )
        self.assertEqual("café".encode(), channel.basic_publish.call_args[1]["body"])
        rb.send_message("q", b"raw")
        pika.BasicProperties.assert_called_with(delivery_mode=2)
        channel.basic_publish.assert_called_with(
            exchange="",
            routing_key="q",
            body=b"raw",
            properties=pika.BasicProperties.return_value,
        )


class HelpersTest(unittest.TestCase):
    def test_settings(self):
        s = rabbitmq.get_rabbitmq_client_settings()
        self.assertEqual({"hostname", "port", "username", "password"}, set(s.keys()))
        self.assertIsInstance(s["port"], int)

    @patch("Products.Reportek.rabbitmq.RabbitMQConnector")
    def test_connection_declares_the_queue(self, connector):
        with rabbitmq.get_rabbitmq_conn("q") as rb:
            self.assertIs(connector.return_value, rb)
            rb.open_connection.assert_called_once_with()
            rb.declare_queue.assert_called_once_with("q")
        rb.close_connection.assert_called_once_with()

    @patch("Products.Reportek.rabbitmq.RabbitMQConnector")
    def test_connections_without_declaring(self, connector):
        rb = connector.return_value
        with rabbitmq.get_rabbitmq_conn("q", dq=False):
            pass
        with rabbitmq.get_rabbitmq_conn_nodqueue("q"):
            pass
        self.assertFalse(rb.declare_queue.called)
        self.assertEqual(2, rb.close_connection.call_count)

    @patch("Products.Reportek.rabbitmq.RabbitMQConnector")
    def test_send(self, connector):
        rb = connector.return_value
        rabbitmq.send_message("hello", queue="q")
        rb.declare_queue.assert_called_once_with("q")
        rb.send_message.assert_called_once_with("q", "hello")
        rb.reset_mock()
        rabbitmq.send_message_nodqueue("hello", queue="q")
        self.assertFalse(rb.declare_queue.called)
        rb.send_message.assert_called_once_with("q", "hello")

    @patch("Products.Reportek.rabbitmq.RabbitMQConnector")
    def test_consume_until_empty(self, connector):
        rb = connector.return_value
        rb.is_queue_empty.side_effect = [False, False, True]
        msgs = [(Mock(delivery_tag=1), None, b"a"), (Mock(delivery_tag=2), None, b"b")]
        rb.get_message.side_effect = msgs
        consumer = Mock()
        rabbitmq.consume_messages(consumer, queue="q")
        self.assertEqual([((m,),) for m in msgs], consumer.call_args_list)
        acks = rb.get_channel.return_value.basic_ack.call_args_list
        self.assertEqual([((1,),), ((2,),)], acks)


class MessagesDataManagerTest(unittest.TestCase):
    def setUp(self):
        self.dm = rabbitmq.MessagesDataManager()
        self.txn = object()

    @patch("Products.Reportek.rabbitmq.send_message")
    def test_commit_sends_the_messages(self, send):
        self.dm.tpc_begin(self.txn)
        self.assertIs(self.txn, self.dm.transaction)
        self.dm.add("q1", "a")
        self.dm.add("q2", "b", dq=False)
        self.dm.tpc_vote(self.txn)
        self.dm.commit(self.txn)
        self.assertEqual(
            [
                (("a",), {"queue": "q1", "dq": True}),
                (("b",), {"queue": "q2", "dq": False}),
            ],
            [(c.args, c.kwargs) for c in send.call_args_list],
        )
        self.assertEqual([], self.dm.messages)
        self.assertIsNone(self.dm.transaction)
        self.dm.tpc_finish(self.txn)

    @patch("Products.Reportek.rabbitmq.logger")
    @patch("Products.Reportek.rabbitmq.send_message")
    def test_commit_retries_then_gives_up(self, send, logger):
        send.side_effect = OSError("down")
        self.dm.tpc_begin(self.txn)
        self.dm.add("q", "a")
        with self.assertRaises(rabbitmq.RabbitMQUnavailable) as raised:
            self.dm.commit(self.txn)
        self.assertTrue(logger.exception.called)
        self.assertIn("Temporary network issue", str(raised.exception))
        self.assertEqual(3, send.call_count)

    @patch("Products.Reportek.rabbitmq.send_message")
    def test_commit_retry_succeeds(self, send):
        send.side_effect = [OSError("blip"), None]
        self.dm.tpc_begin(self.txn)
        self.dm.add("q", "a")
        self.dm.commit(self.txn)
        self.assertEqual(2, send.call_count)

    def test_another_transaction_is_refused(self):
        self.dm.tpc_begin(self.txn)
        with self.assertRaises(TypeError):
            self.dm.commit(object())
        with self.assertRaises(TypeError):
            self.dm.tpc_abort(object())

    def test_abort_drops_the_messages(self):
        self.dm.tpc_begin(self.txn)
        self.dm.add("q", "a")
        self.dm.abort(self.txn)
        self.assertEqual([], self.dm.messages)
        self.dm.add("q", "a")
        self.dm.tpc_abort(self.txn)
        self.assertEqual([], self.dm.messages)
        self.assertIsNone(self.dm.transaction)
        self.dm.transaction = self.txn
        self.assertIs(self.txn, self.dm.txn)
        self.assertEqual("MessagesDataManager", self.dm.sortKey())

    def test_savepoint_rollback(self):
        self.dm.add("q", "a")
        sp = self.dm.savepoint()
        self.dm.add("q", "b")
        sp.rollback()
        self.assertEqual([("q", "a", True)], self.dm.messages)

    def test_stale_savepoints_are_refused(self):
        sp = self.dm.savepoint()
        self.dm.transaction = object()
        with self.assertRaises(TypeError):
            sp.rollback()
        self.dm.transaction = sp.transaction
        self.dm.sp = sp.sp - 1
        with self.assertRaises(TypeError):
            sp.rollback()

    @patch("Products.Reportek.rabbitmq.send_message")
    def test_queue_msg_sends_on_commit_only(self, send):
        transaction.begin()
        try:
            rabbitmq.queue_msg("a", queue="q")
            self.assertFalse(send.called)
            transaction.commit()
        finally:
            transaction.abort()
        send.assert_called_once_with("a", queue="q", dq=True)

    @patch("Products.Reportek.rabbitmq.send_message")
    def test_queue_msg_aborted(self, send):
        transaction.begin()
        rabbitmq.queue_msg("a", queue="q")
        transaction.abort()
        self.assertFalse(send.called)
