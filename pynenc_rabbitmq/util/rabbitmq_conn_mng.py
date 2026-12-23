"""RabbitMQ connection management with thread safety."""

import logging
import os
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pika

if TYPE_CHECKING:
    from collections.abc import Generator

    from pynenc_rabbitmq.conf.config_rabbitmq import ConfigRabbitMq

logger = logging.getLogger(__name__)


class ConnectionManager:
    """
    Keeps one RabbitMQ connection per thread and process.

    A forked worker inherits the connection of its parent. Two processes on one
    connection mix up their replies and lose messages, so a connection is used
    and closed only by the process that opened it.
    """

    def __init__(self, conf: "ConfigRabbitMq") -> None:
        self.conf = conf
        self._local = threading.local()

    def _get_connection_parameters(self) -> pika.ConnectionParameters:
        """
        Create connection parameters from configuration.

        :return: Configured connection parameters for RabbitMQ
        """
        credentials = pika.PlainCredentials(
            self.conf.rabbitmq_username, self.conf.rabbitmq_password
        )

        return pika.ConnectionParameters(
            host=self.conf.rabbitmq_host,
            port=self.conf.rabbitmq_port,
            virtual_host=self.conf.rabbitmq_virtual_host,
            credentials=credentials,
            heartbeat=self.conf.rabbitmq_heartbeat,
            connection_attempts=self.conf.rabbitmq_connection_attempts,
            retry_delay=self.conf.rabbitmq_retry_delay,
        )

    def _own_connection(self) -> pika.BlockingConnection | None:
        """Return this thread's connection, unless a parent process opened it."""
        if getattr(self._local, "pid", None) != os.getpid():
            return None
        connection: pika.BlockingConnection | None = self._local.connection
        return connection

    def _ensure_connection(self) -> pika.BlockingConnection:
        """
        Ensure we have a valid thread-local connection.

        Creates one connection per thread since BlockingConnection is not thread-safe.

        :return: Active BlockingConnection instance for current thread
        """
        connection = self._own_connection()
        if connection is None or connection.is_closed:
            thread_name = threading.current_thread().name
            logger.info(
                "Creating new RabbitMQ connection for thread %s to %s:%s/%s",
                thread_name,
                self.conf.rabbitmq_host,
                self.conf.rabbitmq_port,
                self.conf.rabbitmq_virtual_host,
            )
            connection = pika.BlockingConnection(self._get_connection_parameters())
            self._local.connection = connection
            self._local.pid = os.getpid()
            logger.info("RabbitMQ connection established for thread %s", thread_name)
        return connection

    @contextmanager
    def get_channel(
        self,
    ) -> "Generator[pika.adapters.blocking_connection.BlockingChannel, None, None]":
        """
        Get a channel within a context manager for safe cleanup.

        Each thread gets its own connection, and channels are created per operation.

        :return: Generator yielding an open channel
        """
        connection = self._ensure_connection()
        channel = connection.channel()

        if self.conf.rabbitmq_confirm_delivery:
            channel.confirm_delivery()

        channel.basic_qos(prefetch_count=self.conf.rabbitmq_prefetch_count)

        try:
            yield channel
        finally:
            try:
                if channel.is_open:
                    channel.close()
            except Exception as e:
                logger.debug("Error closing channel (may already be closed): %s", e)

    def close(self) -> None:
        """Close this thread's connection if this process opened it."""
        connection = self._own_connection()
        if connection is None:
            return
        try:
            if not connection.is_closed:
                connection.close()
                logger.info(
                    "RabbitMQ connection closed for thread %s",
                    threading.current_thread().name,
                )
        except Exception as e:
            logger.debug("Error closing connection (may already be closed): %s", e)
        finally:
            self._local.connection = None
