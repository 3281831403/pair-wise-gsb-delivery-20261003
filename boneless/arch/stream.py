from collections import deque
from enum import Enum

from . import opcode


__all__ = [
    "DecodeStatus", "DecodeResult", "InstructionStreamDecoder", "InstructionDecoderBank",
    "DecodeState", "DecodedInstruction", "StreamDecoder", "DecoderBank",
    "DecodeQueue", "DecodeBuffer", "InstructionDecodeQueue",
]


class DecodeStatus(str, Enum):
    """State of one streaming decode attempt."""

    EMPTY   = "empty"
    PENDING = "pending"
    VALID   = "valid"
    INVALID = "invalid"
    FULL    = "full"

    IDLE     = "empty"
    WAITING  = "pending"
    OK       = "valid"
    SUCCESS  = "valid"
    ERROR    = "invalid"


class DecodeResult:
    """Immutable result of accepting or rejecting one word of an instruction stream.

    ``token`` identifies the instruction transaction, not the decoded object. Two instructions
    whose textual forms happen to be equal therefore still have distinct commit identities.
    """

    __slots__ = [
        "status", "instr", "length", "token", "pc", "words", "value", "reason",
    ]

    def __init__(self, status, *, instr=None, length=0, token=None, pc=None,
                 words=(), value=None, reason=None):
        self.status = status
        self.instr  = instr
        self.length = length
        self.token  = token
        self.pc     = pc
        self.words  = tuple(words)
        self.value  = value
        self.reason = reason

    @property
    def instruction(self):
        return self.instr

    @property
    def state(self):
        return self.status

    @property
    def insn(self):
        return self.instr

    @property
    def id(self):
        return self.token

    @property
    def sequence(self):
        return self.token

    @property
    def commit_id(self):
        return self.token

    @property
    def pending_token(self):
        return self.token if self.pending else None

    @property
    def ext13(self):
        return self.value if self.pending else None

    @property
    def valid(self):
        return self.status is DecodeStatus.VALID

    @property
    def ok(self):
        return self.valid

    @property
    def success(self):
        return self.valid

    @property
    def complete(self):
        return self.valid

    @property
    def done(self):
        return self.valid or self.invalid

    @property
    def pending(self):
        return self.status is DecodeStatus.PENDING

    @property
    def waiting(self):
        return self.pending

    @property
    def empty(self):
        return self.status is DecodeStatus.EMPTY

    @property
    def invalid(self):
        return self.status is DecodeStatus.INVALID

    @property
    def error(self):
        return self.invalid

    @property
    def full(self):
        return self.status is DecodeStatus.FULL

    @property
    def is_zero(self):
        return self.valid and self.value == 0

    @property
    def zero(self):
        return self.is_zero

    def __bool__(self):
        return self.valid

    def __iter__(self):
        return iter((self.instr, self.length))

    def __repr__(self):
        if self.valid:
            return (f"DecodeResult({self.status.value}, {self.instr!r}, "
                    f"length={self.length}, token={self.token!r})")
        return f"DecodeResult({self.status.value}, token={self.token!r})"

    def __eq__(self, other):
        if isinstance(other, DecodeResult):
            return all(getattr(self, name) == getattr(other, name)
                       for name in self.__slots__)
        if isinstance(other, tuple) and self.valid and len(other) == 2:
            return (self.instr, self.length) == other
        return NotImplemented

    def __hash__(self):
        return hash((self.status, self.instr, self.length, self.token, self.pc,
                     self.words, self.value, self.reason))


class InstructionStreamDecoder:
    """Incrementally decode a sequence of 16-bit words.

    An EXTI word is retained as pending state until the adjacent word arrives.  The pending
    state is not a completed instruction, so an empty input, a waiting prefix, and a valid
    instruction whose immediate happens to be zero are all distinguishable.

    A boundary or cancellation clears only pending state.  Completed results already in the
    output storage retain their tokens and values.
    """

    def __init__(self, *, capacity=None, depth=None, instr_cls=None):
        if capacity is None:
            capacity = depth
        if capacity is not None and capacity < 0:
            raise ValueError("Capacity must be non-negative")
        self.capacity = capacity
        self.depth = capacity
        self.max_entries = capacity
        self.instr_cls = instr_cls or opcode.Instr
        self._pending = None
        self._results = deque()
        self._next_token = 0
        self._last = DecodeResult(DecodeStatus.EMPTY)

    def _new_token(self):
        token = self._next_token
        self._next_token += 1
        return token

    def _result(self, status, *, instr=None, length=0, token=None, pc=None,
                words=(), value=None, reason=None):
        result = DecodeResult(status, instr=instr, length=length, token=token, pc=pc,
                              words=words, value=value, reason=reason)
        self._last = result
        return result

    def _store(self, result):
        if self.capacity is not None and len(self._results) >= self.capacity:
            return self._result(DecodeStatus.FULL, token=result.token, pc=result.pc,
                                words=result.words, value=result.value,
                                reason="result storage full")
        self._results.append(result)
        self._last = result
        return result

    @property
    def status(self):
        return self._last.status

    @property
    def pending(self):
        return self._pending is not None

    @property
    def waiting(self):
        return self.pending

    @property
    def empty(self):
        return not self.pending and not self._results

    @property
    def level(self):
        return len(self._results) + (1 if self.pending else 0)

    @property
    def occupied(self):
        return self.level

    @property
    def available(self):
        if self.capacity is None:
            return None
        return self.capacity - self.level

    @property
    def full(self):
        return self.capacity is not None and self.level >= self.capacity

    @property
    def next_token(self):
        return self._next_token

    @property
    def results(self):
        return tuple(self._results)

    def __len__(self):
        return self.level

    def __iter__(self):
        return iter(self._results)

    @property
    def pending_token(self):
        return None if self._pending is None else self._pending["token"]

    def pending_result(self):
        if self._pending is None:
            return self._result(DecodeStatus.EMPTY)
        pending = self._pending
        return self._result(
            DecodeStatus.PENDING,
            token=pending["token"],
            pc=pending["pc"],
            words=(pending["word"],),
            value=pending["ext13"],
        )

    def read_empty(self):
        """Publish an empty read without changing pending or completed state."""

        return self._result(DecodeStatus.EMPTY)

    def push(self, word=None, *, valid=True, token=None, pc=None):
        """Accept one input word and return its decode status.

        On a successful short instruction, the result is complete in this call.  A long
        instruction becomes complete when its adjacent consumer word is pushed.
        """

        if not valid or word is None:
            return self.read_empty()

        if self.full and self._pending is None:
            return self._result(DecodeStatus.FULL, reason="result storage full")

        word = int(word) & 0xffff

        if self._pending is None:
            if word & self.instr_cls._ext_mask == self.instr_cls._ext_code:
                pending_token = self._new_token() if token is None else token
                self._pending = {
                    "word": word,
                    "ext13": word & self.instr_cls._i13_mask,
                    "token": pending_token,
                    "pc": pc,
                }
                return self.pending_result()

            return self._decode_single(word, token=token, pc=pc, words=(word,))

        pending = self._pending
        self._pending = None

        if word & self.instr_cls._ext_mask == self.instr_cls._ext_code:
            pending_token = self._new_token() if token is None else token
            self._pending = {
                "word": word,
                "ext13": word & self.instr_cls._i13_mask,
                "token": pending_token,
                "pc": pc,
            }
            return self.pending_result()

        try:
            instr = self.instr_cls.from_int(word)
        except ValueError as error:
            result = self._result(DecodeStatus.INVALID, token=pending["token"],
                                  pc=pending["pc"], words=(pending["word"], word),
                                  reason=str(error))
            return self._store(result)

        if hasattr(instr, "imm"):
            ext_value = self.instr_cls._signed_immediate(
                (pending["ext13"] << 3) | (word & self.instr_cls._i3_mask))
            instr.imm.value = ext_value
            result = self._result(DecodeStatus.VALID, instr=instr, length=2,
                                  token=pending["token"], pc=pending["pc"],
                                  words=(pending["word"], word), value=ext_value)
        else:
            result = self._result(DecodeStatus.VALID, instr=instr, length=1,
                                  token=pending["token"], pc=pending["pc"],
                                  words=(pending["word"], word), value=None)
        return self._store(result)

    enqueue = push
    accept = push

    def feed(self, words, **kwargs):
        if isinstance(words, int):
            return self.push(words, **kwargs)
        return self.decode(words, **kwargs)

    def _decode_single(self, word, *, token=None, pc=None, words=()):
        try:
            instr = self.instr_cls.from_int(word)
        except ValueError as error:
            return self._result(DecodeStatus.INVALID, token=token, pc=pc,
                                words=words, reason=str(error))

        result_token = self._new_token() if token is None else token
        if hasattr(instr, "imm"):
            value = int(instr.imm)
        else:
            value = None
        result = self._result(DecodeStatus.VALID, instr=instr, length=1,
                              token=result_token, pc=pc, words=words, value=value)
        return self._store(result)

    def push_many(self, words, *, token=None, pc=None):
        for word in words:
            yield self.push(word, token=token, pc=pc)

    def decode(self, words, *, token=None, pc=None):
        return list(self.push_many(words, token=token, pc=pc))

    def pop(self):
        if self._results:
            return self._results.popleft()
        if self.pending:
            return self.pending_result()
        return self.read_empty()

    def drain(self):
        results = list(self._results)
        self._results.clear()
        return results

    def cancel(self):
        """Discard an uncommitted prefix without disturbing completed results."""

        self._pending = None
        return self.read_empty()

    abort = cancel
    boundary = cancel
    flush = cancel
    redirect = cancel

    def reset(self):
        self._pending = None
        self._results.clear()
        self._next_token = 0
        self._last = DecodeResult(DecodeStatus.EMPTY)

    def finish(self):
        """Finish the current stream, reporting an incomplete prefix if one remains."""

        if self.pending:
            return self.pending_result()
        return self.read_empty()


class InstructionDecoderBank:
    """Independent streaming decoders for non-interacting input ports."""

    def __init__(self, ports=1, *, capacity=None, depth=None, instr_cls=None):
        if ports < 1:
            raise ValueError("At least one port is required")
        self.ports = [
            InstructionStreamDecoder(capacity=capacity, depth=depth, instr_cls=instr_cls)
            for _ in range(ports)
        ]

    def __len__(self):
        return len(self.ports)

    def __iter__(self):
        return iter(self.ports)

    def __getitem__(self, port):
        return self.ports[port]

    def push(self, port, word=None, **kwargs):
        return self.ports[port].push(word, **kwargs)

    def push_many(self, operations):
        """Process independent operations while preserving the caller's output order."""

        return [self.push(port, word) for port, word in operations]

    push_parallel = push_many

    def feed(self, port, words, **kwargs):
        return self.ports[port].feed(words, **kwargs)

    def pop(self, port):
        return self.ports[port].pop()

    def cancel(self, port=None):
        if port is None:
            return [decoder.cancel() for decoder in self.ports]
        return self.ports[port].cancel()

    def reset(self):
        for decoder in self.ports:
            decoder.reset()


DecodeState = DecodeStatus
DecodedInstruction = DecodeResult
StreamDecoder = InstructionStreamDecoder
DecoderBank = InstructionDecoderBank
DecodeQueue = InstructionStreamDecoder
DecodeBuffer = InstructionStreamDecoder
InstructionDecodeQueue = InstructionStreamDecoder
