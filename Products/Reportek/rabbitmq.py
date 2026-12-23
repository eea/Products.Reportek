"""Configuration and utilities for RabbitMQ client."""

import logging
import os
from contextlib import contextmanager

import pika
import transaction

logger = logging.getLogger("Reportek")
logger.setLevel(logging.DEBUG)
ch = logging.StreamHandler()
ch.setLevel(logging.DEBUG)
formatter = logging.Formatter(
    "%(asctime)s - %(name)s/%(filename)s/%(funcName)s - %(levelname)s - %(message)s"
)
ch.setFormatter(formatter)
logger.addHandler(ch)


class RabbitMQUnavailable(Exception):
    """The queued messages could not be sent to RabbitMQ."""


class RabbitMQConnector(object):
    """Minimal RabbitMQ connector using pika directly.

    Replaces eea.rabbitmq.client which is incompatible with pika>=1.0.
    """

    def __init__(self, rabbit_host, rabbit_port, rabbit_username, rabbit_password):
        self.__rabbit_connection = None
        self.__rabbit_channel = None
        self.__rabbit_host = rabbit_host
        self.__rabbit_port = rabbit_port
        self.__rabbit_credentials = pika.PlainCredentials(
            rabbit_username, rabbit_password
        )

    def open_connection(self):
        try:
            self.__rabbit_connection = pika.BlockingConnection(
                pika.ConnectionParameters(
                    host=self.__rabbit_host,
                    port=self.__rabbit_port,
                    credentials=self.__rabbit_credentials,
                    heartbeat=0,
                )
            )
            self.__rabbit_channel = self.__rabbit_connection.channel()
        except Exception as err:
            logger.exception(
                "CONNECTING to RabbitMQ at %s:%s FAILED with error: %s",
                self.__rabbit_host,
                self.__rabbit_port,
                err,
            )
        else:
            logger.info(
                "CONNECTING to RabbitMQ at %s:%s OK",
                self.__rabbit_host,
                self.__rabbit_port,
            )

    def close_connection(self):
        try:
            self.__rabbit_connection.close()
            self.__rabbit_connection = None
            self.__rabbit_channel = None
        except Exception as err:
            logger.exception(
                "DISCONNECTING from RabbitMQ at %s:%s FAILED with error: %s",
                self.__rabbit_host,
                self.__rabbit_port,
                err,
            )
        else:
            logger.info(
                "DISCONNECTING from RabbitMQ at %s:%s OK",
                self.__rabbit_host,
                self.__rabbit_port,
            )

    def get_channel(self):
        return self.__rabbit_channel

    def get_queue_status(self, queue_name):
        return self.__rabbit_channel.queue_declare(queue=queue_name, passive=True)

    def is_queue_empty(self, queue_name):
        status = self.get_queue_status(queue_name)
        is_empty = status.method.message_count == 0
        logger.info("QUEUE %s is empty = %s", queue_name, is_empty)
        return is_empty

    def declare_queue(self, queue_name):
        self.__rabbit_channel.queue_declare(
            queue=queue_name, durable=True, exclusive=False, auto_delete=False
        )
        logger.info("DECLARE QUEUE '%s'", queue_name)

    def send_message(self, queue_name, body):
        properties = {"delivery_mode": 2}
        if isinstance(body, str):
            body = body.encode("utf-8")
            properties["content_encoding"] = "utf-8"
        self.__rabbit_channel.basic_publish(
            exchange="",
            routing_key=queue_name,
            body=body,
            properties=pika.BasicProperties(**properties),
        )
        logger.info("SENT %r in %r", body, queue_name)

    def get_message(self, queue_name):
        return self.__rabbit_channel.basic_get(queue=queue_name, auto_ack=False)


RABBITMQ_HOST = str(os.environ.get("RABBITMQ_HOST", "") or "localhost")
RABBITMQ_PORT = int(os.environ.get("RABBITMQ_PORT", "") or "5672")
RABBITMQ_USER = str(os.environ.get("RABBITMQ_USER", ""))
RABBITMQ_PASS = str(os.environ.get("RABBITMQ_PASS", ""))


def get_rabbitmq_client_settings():
    """Return the settings from env variables"""
    s = {}
    s["hostname"] = RABBITMQ_HOST
    s["port"] = RABBITMQ_PORT
    s["username"] = RABBITMQ_USER
    s["password"] = RABBITMQ_PASS
    return s


@contextmanager
def get_rabbitmq_conn(queue, context=None, dq=True):
    """Context manager to connect to RabbitMQ"""

    s = get_rabbitmq_client_settings()

    rb = RabbitMQConnector(
        s.get("hostname"), s.get("port"), s.get("username"), s.get("password")
    )
    rb.open_connection()
    if dq:
        rb.declare_queue(queue)

    yield rb

    rb.close_connection()


@contextmanager
def get_rabbitmq_conn_nodqueue(queue, context=None):
    """Context manager to connect to RabbitMQ"""

    s = get_rabbitmq_client_settings()

    rb = RabbitMQConnector(
        s.get("hostname"), s.get("port"), s.get("username"), s.get("password")
    )
    rb.open_connection()

    yield rb

    rb.close_connection()


def consume_messages(consumer, queue=None, context=None):
    """Executes the callback on all messages existing in the queue"""

    with get_rabbitmq_conn(queue, context) as conn:
        while not conn.is_queue_empty(queue):
            msg = conn.get_message(queue)
            consumer(msg)
            conn.get_channel().basic_ack(msg[0].delivery_tag)


class MessagesDataManager(object):
    """Transaction aware data manager for RabbitMQ connections"""

    def __init__(self):
        self.sp = 0
        self.messages = []
        self.txn = None

    @property
    def transaction(self):
        return self.txn

    @transaction.setter
    def transaction(self, value):
        self.txn = value

    def tpc_begin(self, txn):
        self.txn = txn

    def tpc_finish(self, txn):
        self.messages = []

    def tpc_vote(self, txn):
        # TODO: vote by trying to connect to rabbitmq server
        pass

    def tpc_abort(self, txn):
        self._checkTransaction(txn)

        if self.txn is not None:
            self.txn = None

        self.messages = []

    def abort(self, txn):
        self.messages = []

    def commit(self, txn):
        self._checkTransaction(txn)

        for queue, msg, dq in self.messages:
            count = 0
            for attempt in transaction.manager.attempts():
                try:
                    send_message(msg, queue=queue, dq=dq)
                    break
                except Exception as e:
                    count += 1
                    if count >= 3:
                        logger.exception(
                            "RabbitMQ Connection exception: {}".format(str(e))
                        )
                        raise RabbitMQUnavailable(
                            """Temporary network issue! Please
                             click the browser's back button and try again."""
                        )

        self.txn = None
        self.messages = []

    def savepoint(self):
        self.sp += 1
        return Savepoint(self)

    def sortKey(self):
        return self.__class__.__name__

    def add(self, queue, msg, dq=True):
        logger.info("Add msg to queue: %s => %s", msg, queue)
        self.messages.append((queue, msg, dq))

    def _checkTransaction(self, txn):
        if txn is not self.txn and self.txn is not None:
            raise TypeError("Transaction missmatch", txn, self.txn)


class Savepoint(object):
    """Savepoint implementation to allow rollback of queued messages"""

    def __init__(self, dm):
        self.dm = dm
        self.sp = dm.sp
        self.messages = dm.messages[:]
        self.transaction = dm.transaction

    def rollback(self):
        if self.transaction is not self.dm.transaction:
            raise TypeError("Attempt to rollback stale rollback")
        if self.dm.sp < self.sp:
            raise TypeError(
                "Attempt to roll back to invalid save point",
                self.sp,
                self.dm.sp,
            )
        self.dm.sp = self.sp
        self.dm.messages = self.messages[:]


def send_message(msg, queue, context=None, dq=True):
    with get_rabbitmq_conn(queue=queue, context=context, dq=dq) as conn:
        conn.send_message(queue, msg)


def send_message_nodqueue(msg, queue, context=None):
    with get_rabbitmq_conn_nodqueue(queue=queue, context=context) as conn:
        conn.send_message(queue, msg)


def queue_msg(msg, queue=None, dq=True):
    """Queues a rabbitmq message in the given queue"""

    _mdm = MessagesDataManager()
    transaction.get().join(_mdm)
    _mdm.add(queue, msg, dq=dq)
