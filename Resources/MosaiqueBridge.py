"""Background OSC client for the companion Mosaïque patch."""

import math
import socket
import struct
import threading


QUERY = "/cecilia/mosaique/query"
MATCH = "/cecilia/mosaique/match"
DONE = "/cecilia/mosaique/done"
DEFAULT_PORTS = (23779, 23780)
MAX_NEIGHBORS = 16


def _osc_string(value):
    data = value.encode("utf-8") + b"\0"
    return data + b"\0" * (-len(data) % 4)


def _read_string(data, start):
    end = data.index(0, start)
    boundary = (end + 4) & ~3
    if boundary > len(data) or any(data[end:boundary]):
        raise ValueError("Invalid OSC string padding.")
    return data[start:end].decode("utf-8"), boundary


def _query_packet(request, point, count):
    return _osc_string(QUERY) + _osc_string(",ifffi") + struct.pack(">ifffi", request, *point, count)


def _reply(data):
    address, offset = _read_string(data, 0)
    tags, offset = _read_string(data, offset)
    if (address == MATCH and len(tags) == 5 and tags[0] == ',' and tags[3] == 's'
            and all(tag in 'if' for tag in (tags[1], tags[2], tags[4]))):
        request, rank = struct.unpack_from(">" + tags[1:3], data, offset)
        label, offset = _read_string(data, offset + 8)
        distance, = struct.unpack(">" + tags[4], data[offset:])
        corpus, slice_id = map(int, label.split())
        if corpus < 0 or slice_id < 0 or not math.isfinite(distance) or distance < 0:
            raise ValueError("Invalid Mosaïque match.")
        return request, rank, (corpus, slice_id)
    if address == DONE and len(tags) == 3 and tags[0] == ',' and all(tag in 'if' for tag in tags[1:]):
        request, count = struct.unpack(">" + tags[1:], data[offset:])
        return request, count, None
    raise ValueError("Unknown Mosaïque bridge message.")


def validate_ports(values):
    if (len(values) != 2 or any(not math.isfinite(port) or port != int(port)
                              or not 1 <= port <= 65535 for port in values)
            or values[0] == values[1]):
        raise ValueError("Bridge Ports needs two different UDP port numbers from 1 to 65535.")
    return tuple(map(int, values))


class BridgeClient:
    """Send only the latest requested lookup and publish complete replies by rank."""

    def __init__(self, request_port, reply_port):
        self._destination = ("127.0.0.1", request_port)
        self._requested = None
        self._result = None
        self._sequence = 0
        self._closing = threading.Event()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._socket.bind(("127.0.0.1", reply_port))
            self._socket.settimeout(0.01)
            self._thread = threading.Thread(target=self._run, name="Mosaïque OSC", daemon=True)
            self._thread.start()
        except BaseException:
            self._socket.close()
            raise

    def request(self, point, count):
        self._sequence = (self._sequence % 2147483647) + 1
        self._requested = (self._sequence, point, count)
        return self._sequence

    @property
    def result(self):
        return self._result

    def close(self):
        self._closing.set()
        self._thread.join()

    def _run(self):
        with self._socket as connection:
            sent = None
            matches = {}
            expected = None
            while not self._closing.is_set():
                requested = self._requested
                if requested is not None and requested is not sent:
                    sent = requested
                    matches.clear()
                    expected = None
                    try:
                        connection.sendto(_query_packet(*sent), self._destination)
                    except OSError:
                        continue
                try:
                    data, _ = connection.recvfrom(2048)
                    request, index, match = _reply(data)
                except (OSError, ValueError, struct.error):
                    continue
                if sent is None or request != sent[0] or not math.isfinite(index) or index != int(index):
                    continue
                if self._result is not None and self._result[0] == request:
                    continue
                index = int(index)
                if match is None and 0 <= index <= sent[2]:
                    expected = index
                elif match is not None and 0 <= index < sent[2]:
                    matches[index] = match
                if expected is not None and all(rank in matches for rank in range(expected)):
                    self._result = (request, tuple(matches[rank] for rank in range(expected)))
