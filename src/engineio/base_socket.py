import time

from . import exceptions
from . import payload


class BaseSocket:
    upgrade_protocols = ['websocket']

    def __init__(self, server, sid):
        self.server = server
        self.sid = sid
        self.queue = self.server.create_queue()
        self.last_ping = time.time()
        self.connected = False
        self.upgrading = False
        self.upgraded = False
        self.closing = False
        self.closed = False
        self.session = {}

    def _check_post_body_length(self, length):
        if length < 0:
            raise exceptions.InvalidRequestBodyError(
                'Invalid CONTENT_LENGTH in request')
        if length > self.server.max_http_buffer_size:
            raise exceptions.ContentTooLongError(
                'Request body length exceeds the maximum allowed size')
        return length

    def _get_post_body_length(self, environ):
        try:
            length = int(environ.get('CONTENT_LENGTH', '0'))
        except (TypeError, ValueError):
            raise exceptions.InvalidRequestBodyError(
                'Invalid CONTENT_LENGTH in request') from None
        return self._check_post_body_length(length)

    def _decode_post_body(self, body, length):
        if len(body) != length:
            raise exceptions.InvalidRequestBodyError(
                'Incomplete request body: expected {} bytes, received {}'
                .format(length, len(body)))
        try:
            encoded_payload = body.decode('utf-8')
        except UnicodeDecodeError:
            raise exceptions.InvalidRequestBodyError(
                'Invalid UTF-8 in request body') from None
        try:
            return payload.Payload(encoded_payload=encoded_payload)
        except ValueError as exc:
            raise exceptions.InvalidRequestBodyError(
                'Invalid request payload: {}'.format(exc)) from exc
