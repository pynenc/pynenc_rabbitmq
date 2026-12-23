"""
Integration test configuration with real RabbitMQ using testcontainers.

This conftest provides fixtures for integration testing with a real RabbitMQ instance
running in a Docker container.
"""

import logging
import os
import signal
import tempfile
from multiprocessing import resource_tracker
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from docker.errors import DockerException
from pynenc import PynencBuilder
from pynenc_tests.util.log import create_test_logger
from testcontainers.rabbitmq import RabbitMqContainer

from pynenc_rabbitmq.util.rabbitmq_client import PynencRabbitMqClient

if TYPE_CHECKING:
    from collections.abc import Generator

    from pynenc import Pynenc

logger = create_test_logger(__name__)


@pytest.fixture(scope="session")
def rabbitmq_container() -> "Generator[RabbitMqContainer, None, None]":
    """
    Start a RabbitMQ container for integration testing.

    Uses testcontainers to spin up a real RabbitMQ instance in Docker.
    The container is shared across the test session for performance.

    :return: Generator yielding a running RabbitMQ container
    :raises RuntimeError: If Docker is not running or accessible
    """
    # Suppress noisy pika logs during container startup
    # The testcontainers library tries to connect before RabbitMQ is ready,
    # causing expected connection failures that are caught and retried
    pika_logger = logging.getLogger("pika")
    original_level = pika_logger.level
    pika_logger.setLevel(logging.CRITICAL)

    try:
        container = RabbitMqContainer("rabbitmq:3.13-management")
        container.start()

        # Set to WARNING for tests (not CRITICAL) - still less noisy than INFO
        pika_logger.setLevel(logging.WARNING)

        # Get connection details
        host = container.get_container_host_ip()
        # testcontainers exposes random ports, get the mapped AMQP port
        port = container.get_exposed_port(container.port)

        logger.info(f"\n{'=' * 80}")
        logger.info("RabbitMQ Container Started:")
        logger.info(f"  Host: {host}")
        logger.info(f"  Port (AMQP): {port}")
        logger.info(f"  Username: {container.username}")
        logger.info(f"  Virtual Host: {container.vhost}")
        logger.info(f"{'=' * 80}\n")

        # Try to get container logs
        try:
            logs = container.get_logs()
            logger.info(f"\n{'=' * 80}\nRabbitMQ Container Logs:\n{'=' * 80}")
            if isinstance(logs, tuple) and len(logs) > 0:
                stdout_logs = (
                    logs[0].decode("utf-8")
                    if isinstance(logs[0], bytes)
                    else str(logs[0])
                )
                # logger.info last 50 lines to avoid overwhelming output
                logger.info("\n".join(stdout_logs.split("\n")[-50:]))
            else:
                logger.info(f"Logs format: {type(logs)}")
                logger.info(str(logs))
            logger.info("=" * 80 + "\n")
        except Exception as e:
            logger.info(f"Could not fetch container logs: {e}")

        yield container

        container.stop()
    except DockerException as e:
        raise RuntimeError(
            "Docker is not running or not accessible. "
            "Please start Docker to run integration tests."
        ) from e
    finally:
        # Restore original logging level
        pika_logger.setLevel(original_level)


@pytest.fixture(scope="function")
def temp_sqlite_db_path() -> "Generator[str, None, None]":
    """
    Create a temporary SQLite database for testing.

    :return: Generator yielding path to temporary database file
    """
    # Create a temporary file
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    logger.info(f"\n[TEST] Created temporary SQLite DB at: {path}")

    yield path

    # Cleanup
    try:
        os.unlink(path)
        logger.info(f"\n[TEST] Removed temporary SQLite DB at: {path}")
    except Exception as e:
        logger.info(f"\n[TEST] Could not remove temp DB {path}: {e}")


@pytest.fixture(scope="function")
def app_instance_builder(
    rabbitmq_container: RabbitMqContainer, temp_sqlite_db_path: str
) -> "Generator['PynencBuilder', None, None]":
    """
    Provide a PynencBuilder configured with RabbitMQ for integration tests.

    :param rabbitmq_container: Running RabbitMQ container
    :param temp_sqlite_db_path: Path to temporary SQLite database
    :return: Generator yielding a configured PynencBuilder instance
    """
    # Clear singleton instances before creating new app
    PynencRabbitMqClient._instances.clear()

    # Get connection details from container
    host = rabbitmq_container.get_container_host_ip()
    port = int(rabbitmq_container.get_exposed_port(rabbitmq_container.port))

    logger.info(f"\nConfiguring app with RabbitMQ AMQP broker: {host}:{port}")

    # Use .rabbitmq_broker() method (not .rabbitmq())
    builder = (
        PynencBuilder()
        .sqlite(temp_sqlite_db_path)
        .rabbitmq_broker(
            host=host,
            port=port,
            username=rabbitmq_container.username,
            password=rabbitmq_container.password,
            virtual_host=rabbitmq_container.vhost,
        )
    )

    yield builder

    # Cleanup
    PynencRabbitMqClient._instances.clear()


@pytest.fixture(scope="function")
def app_instance(
    app_instance_builder: "PynencBuilder",
) -> "Generator['Pynenc', None, None]":
    """
    Provide a Pynenc app instance with real RabbitMQ backend for integration tests.

    :param app_instance_builder: Configured PynencBuilder instance
    :return: Generator yielding a Pynenc app instance
    """
    app = app_instance_builder.build()

    yield app

    # Cleanup
    app.purge()


def pytest_sessionfinish() -> None:
    """
    Kill the workers left by tests that kill their runner.

    On Linux, Python waits at exit for its resource tracker, and the tracker
    waits until every process that holds its pipe has ended. A worker that
    outlives its runner would keep pytest from exiting.
    """
    tracker: Any = vars(resource_tracker)["_resource_tracker"]
    if tracker._fd is None or not Path("/proc/self/fd").exists():
        return
    pipe = os.readlink(f"/proc/self/fd/{tracker._fd}")
    for process in Path("/proc").glob("[0-9]*"):
        pid = int(process.name)
        try:
            if pid not in (os.getpid(), tracker._pid) and any(
                os.readlink(fd) == pipe for fd in (process / "fd").iterdir()
            ):
                os.kill(pid, signal.SIGKILL)
        except OSError:
            continue
