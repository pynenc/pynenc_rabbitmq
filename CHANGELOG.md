# Changelog

## 0.4.1 - 2026-12-23

### Fixed

- A worker process forked from a connected parent now opens its own RabbitMQ
  connection. Sharing the parent's connection could lose tasks on Linux.

## 0.4.0 - 2026-08-31

### Added

- One durable RabbitMQ priority queue per Pynenc logical queue.
- Documented lossy normalization of Pynenc float priorities to RabbitMQ's
  native 0-255 integer range.
- Application-isolated physical queues on shared RabbitMQ virtual hosts.

### Changed

- Requires Pynenc 0.4.0 and Python 3.12 or newer.
