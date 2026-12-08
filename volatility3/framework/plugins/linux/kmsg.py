# This file is Copyright 2021 Volatility Foundation and licensed under the Volatility Software License 1.0
# which is available at https://www.volatilityfoundation.org/license/vsl-v1.0
#
import re
import logging
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Generator, Iterator, List, Optional, Tuple

from volatility3.framework import (
    class_subclasses,
    constants,
    exceptions,
    interfaces,
    renderers,
)
from volatility3.framework.configuration import requirements
from volatility3.framework.objects import utility

vollog = logging.getLogger(__name__)

GAP_SIZE = 0x1000


def format_gap(start: int, end: int) -> str:
    """Formats an unreadable address range in a way that is obvious in output."""
    return f"<GAP:unreadable 0x{start:x}-0x{end:x}>"


class DescStateEnum(Enum):
    desc_miss = -1  # ID mismatch (pseudo state)
    desc_reserved = 0x0  # reserved, in use by writer
    desc_committed = 0x1  # committed by writer, could get reopened
    desc_finalized = 0x2  # committed, no further modification allowed
    desc_reusable = 0x3  # free, not yet used by any writer


@dataclass
class TextResult:
    """The decoded text and any address ranges that could not be read."""

    text: str
    complete: bool
    gaps: Tuple[Tuple[int, int], ...] = ()


@dataclass
class KmsgRecord:
    """A single kernel log message plus the metadata needed to prove its order."""

    facility: str
    level: str
    timestamp: str
    caller: Optional[str]
    line: str
    seq: Optional[int] = None
    descriptor_id: Optional[int] = None
    state: str = "confirmed"
    status: str = "confirmed"
    gaps: Tuple[Tuple[int, int], ...] = ()

    def as_legacy_tuple(self) -> Tuple[str, str, str, Optional[str], str]:
        return self.facility, self.level, self.timestamp, self.caller, self.line


def decode_state_var(counter: int, bits: int) -> Tuple[int, DescStateEnum]:
    """Decode an ``atomic_long_t`` descriptor state into its ID and state.

    The low bits hold the descriptor ID, whilst the top two bits hold the
    descriptor state.  Masking is explicit because Python integers do not wrap
    at the width of the guest's ``unsigned long``.
    """

    counter &= (1 << bits) - 1
    flags_shift = bits - 2
    state = DescStateEnum((counter >> flags_shift) & 3)
    id_mask = ((1 << bits) - 1) ^ (3 << flags_shift)
    return counter & id_mask, state


def _read_byte_range(layer, addr: int, length: int) -> TextResult:
    """Read a range without discarding readable bytes around unreadable pages."""

    if length <= 0:
        return TextResult("", True, ())

    pieces: List[Tuple[int, bytes]] = []
    gaps: List[Tuple[int, int]] = []
    end = addr + length

    def read_valid(start: int, size: int) -> None:
        try:
            pieces.append((start, layer.read(start, size)))
        except exceptions.InvalidAddressException:
            gaps.append((start, start + size))

    def walk(start: int, size: int) -> None:
        if size <= 0:
            return

        try:
            valid = layer.is_valid(start, size)
        except exceptions.InvalidAddressException:
            valid = False

        if valid:
            read_valid(start, size)
            return

        if size <= 8:
            for byte in range(start, start + size):
                try:
                    byte_valid = layer.is_valid(byte, 1)
                except exceptions.InvalidAddressException:
                    byte_valid = False
                if byte_valid:
                    read_valid(byte, 1)
                else:
                    gaps.append((byte, byte + 1))
            return

        # A missing page normally fails all probes.  Avoid recursively splitting it
        # down to individual bytes just to discover that the entire page is absent.
        if size >= GAP_SIZE // 4:
            probes = [start + (size - 1) * index // 8 for index in range(9)]
            probe_valid = False
            for probe in probes:
                try:
                    if layer.is_valid(probe, 1):
                        probe_valid = True
                        break
                except exceptions.InvalidAddressException:
                    pass
            if not probe_valid:
                gaps.append((start, start + size))
                return

        midpoint = start + size // 2
        walk(start, midpoint - start)
        walk(midpoint, start + size - midpoint)

    walk(addr, length)

    merged_gaps: List[Tuple[int, int]] = []
    for start, stop in sorted(gaps):
        if merged_gaps and start <= merged_gaps[-1][1]:
            merged_gaps[-1] = (merged_gaps[-1][0], max(merged_gaps[-1][1], stop))
        else:
            merged_gaps.append((start, stop))

    events: List[Tuple[int, int, Optional[bytes]]] = [
        (start, start + len(data), data) for start, data in pieces
    ]
    events.extend((start, stop, None) for start, stop in merged_gaps)
    events.sort(key=lambda event: event[0])

    text: List[str] = []
    cursor = addr
    for start, stop, data in events:
        if start > cursor:
            text.append(format_gap(cursor, start))
        if data is None:
            text.append(format_gap(start, stop))
        else:
            text.append(data.decode(encoding="utf8", errors="replace"))
        cursor = max(cursor, stop)

    if cursor < end:
        text.append(format_gap(cursor, end))

    return TextResult("".join(text), not merged_gaps, tuple(merged_gaps))


def read_text_block(
    layer,
    data_addr: int,
    ring_size: int,
    begin_lpos: int,
    next_lpos: int,
    id_size: int,
    text_len: int,
) -> TextResult:
    """Read a printk text data block, including blocks that wrap."""

    if begin_lpos & 1:
        return TextResult("", True, ())

    if ring_size <= 0 or data_addr <= 0:
        return TextResult(
            format_gap(data_addr, data_addr + max(text_len, 0)),
            False,
            (),
        )

    begin_index = begin_lpos % ring_size
    next_index = next_lpos % ring_size

    if begin_lpos < next_lpos:
        block_size = next_lpos - begin_lpos
    elif begin_lpos > next_lpos:
        block_size = (ring_size - begin_index) + next_index
    else:
        return TextResult("", True, ())

    usable = max(block_size - id_size, 0)
    length = min(max(text_len, 0), usable)
    if length == 0:
        return TextResult("", True, ())

    # The block's data follows its leading ID and may wrap at the ring boundary.
    cursor = (begin_lpos + id_size) % ring_size
    remaining = length
    results: List[TextResult] = []
    while remaining > 0:
        chunk = min(remaining, ring_size - cursor)
        results.append(_read_byte_range(layer, data_addr + cursor, chunk))
        remaining -= chunk
        cursor = 0

    combined_text = "".join(result.text for result in results)
    combined_gaps = tuple(gap for result in results for gap in result.gaps)
    return TextResult(
        combined_text,
        all(result.complete for result in results),
        combined_gaps,
    )


class ABCKmsg(ABC):
    """Kernel log buffer reader"""

    LEVELS = (
        "emerg",  # system is unusable
        "alert",  # action must be taken immediately
        "crit",  # critical conditions
        "err",  # error conditions
        "warn",  # warning conditions
        "notice",  # normal but significant condition
        "info",  # informational
        "debug",  # debug-level messages
    )

    FACILITIES = (
        "kern",  # kernel messages
        "user",  # random user-level messages
        "mail",  # mail system
        "daemon",  # system daemons
        "auth",  # security/authorization messages
        "syslog",  # messages generated internally by syslogd
        "lpr",  # line printer subsystem
        "news",  # network news subsystem
        "uucp",  # UUCP subsystem
        "cron",  # clock daemon
        "authpriv",  # security/authorization messages (private)
        "ftp",  # FTP daemon
    )

    def __init__(
        self,
        context: interfaces.context.ContextInterface,
        config: interfaces.configuration.HierarchicalDict,
    ):
        self._context = context
        self._config = config
        self.vmlinux = context.modules[self._config["kernel"]]
        self.layer_name = self.vmlinux.layer_name  # type: ignore
        self.long_unsigned_int_size = self.vmlinux.get_type("pointer").size

    @classmethod
    def run_all(
        cls,
        context: interfaces.context.ContextInterface,
        config: interfaces.configuration.HierarchicalDict,
    ) -> Iterator[Tuple[str, str, str, Optional[str], str]]:
        """It calls each subclass symtab_checks() to test the required
        conditions to that specific kernel implementation.

        Args:
            context: The volatility3 context on which to operate
            config: Core configuration

        Yields:
            The kmsg records. Same as run()
        """
        vmlinux = context.modules[config["kernel"]]

        kmsg_inst = None  # type: ignore
        for subclass in class_subclasses(cls):
            if not subclass.symtab_checks(vmlinux=vmlinux):
                vollog.log(
                    constants.LOGLEVEL_VVVV,
                    "Kmsg implementation '%s' doesn't match this memory dump",
                    subclass.__name__,
                )
                continue

            vollog.log(
                constants.LOGLEVEL_VVVV,
                "Kmsg implementation '%s' matches!",
                subclass.__name__,
            )
            kmsg_inst = subclass(context=context, config=config)
            yield from kmsg_inst.run()
            # So far, it only allows a single implementation to be executed for each
            # specific kernel.
            break

        if kmsg_inst is None:
            vollog.error(
                "Unsupported kernel ring buffer implementation. Please file a bug on our issue tracker with your specific kernel version."
            )

    @classmethod
    def run_all_records(
        cls,
        context: interfaces.context.ContextInterface,
        config: interfaces.configuration.HierarchicalDict,
    ) -> Iterator[KmsgRecord]:
        """Runs the matching implementation and yields records with metadata.

        Unlike :meth:`run_all`, this view keeps the descriptor state, logical
        sequence number, and any unreadable text ranges attached to each record.
        """

        vmlinux = context.modules[config["kernel"]]

        kmsg_inst = None  # type: ignore
        for subclass in class_subclasses(cls):
            if not subclass.symtab_checks(vmlinux=vmlinux):
                vollog.log(
                    constants.LOGLEVEL_VVVV,
                    "Kmsg implementation '%s' doesn't match this memory dump",
                    subclass.__name__,
                )
                continue

            vollog.log(
                constants.LOGLEVEL_VVVV,
                "Kmsg implementation '%s' matches!",
                subclass.__name__,
            )
            kmsg_inst = subclass(context=context, config=config)
            yield from kmsg_inst.run_records()
            break

        if kmsg_inst is None:
            vollog.error(
                "Unsupported kernel ring buffer implementation. Please file a bug on our issue tracker with your specific kernel version."
            )

    @abstractmethod
    def run(self) -> Iterator[Tuple[str, str, str, Optional[str], str]]:
        """Walks through the specific kernel implementation.

        Returns:
            tuple:
                facility [str]: The log facility: kern, user, etc. See FACILITIES
                level [str]: The log level: info, debug, etc. See LEVELS
                timestamp [str]: The message timestamp. See nsec_to_sec_str()
                caller [str]: The caller ID: CPU(1) or Task(1234). See get_caller()
                line [str]: The log message.
        """

    def run_records(self) -> Iterator[KmsgRecord]:
        """Yields implementation records, adding metadata where available."""

        for facility, level, timestamp, caller, line in self.run():
            yield KmsgRecord(facility, level, timestamp, caller, line)

    @classmethod
    @abstractmethod
    def symtab_checks(cls, vmlinux: interfaces.context.ModuleInterface) -> bool:
        """This method on each sublasss will be called to evaluate if the kernel
        being analyzed fulfill the type & symbols requirements for the implementation.
        The first class returning True will be instantiated and called via the
        run() method.

        Returns:
            bool: True if the kernel being analyzed fulfill the class requirements.
        """

    def get_string(self, addr: int, length: int) -> Optional[str]:
        layer = self._context.layers[self.layer_name]
        if not layer.is_valid(addr, length):
            vollog.warning("Failed to read log record at address 0x%x", addr)
            return None

        txt = layer.read(addr, length)

        return txt.decode(encoding="utf8", errors="replace")

    def get_string_with_gaps(self, addr: int, length: int) -> TextResult:
        """Reads a string and preserves readable portions around bad pages."""

        layer = self._context.layers[self.layer_name]
        return _read_byte_range(layer, addr, length)

    def nsec_to_sec_str(self, nsec: int) -> str:
        # See kernel/printk/printk.c:print_time()
        #   Here, we could simply do:
        #       "%.6f" % (nsec / 1000000000.0)
        #   However, that will cause a roundoff error. For instance, using
        #   17110365556 as input, the above will result in 17.110366.
        #   While the kernel print_time function will result in 17.110365.
        #   This might seem insignificant but it could cause some issues
        #   when compared with userland tool results or when used in
        #   timelines.
        return f"{nsec // 1000000000}.{(nsec % 1000000000) // 1000:06}"

    def get_timestamp_in_sec_str(self, obj) -> str:
        # obj could be log, printk_log or printk_info
        return self.nsec_to_sec_str(obj.ts_nsec)

    def get_caller(self, obj) -> Optional[str]:
        # In some kernel versions, it's only available if CONFIG_PRINTK_CALLER is defined.
        # caller_id is a member of printk_log struct from 5.1 to the latest 5.9
        # From kernels 5.10 on, it's a member of printk_info struct
        if obj.has_member("caller_id"):
            return self.get_caller_text(obj.caller_id)

        return None

    def get_caller_text(self, caller_id) -> str:
        caller_name = "CPU" if caller_id & 0x80000000 else "Task"
        caller = f"{caller_name}({caller_id & ~0x80000000})"
        return caller

    def get_prefix(self, obj) -> Tuple[int, int, str, Optional[str]]:
        # obj could be log, printk_log or printk_info
        return (
            obj.facility,
            obj.level,
            self.get_timestamp_in_sec_str(obj),
            self.get_caller(obj),
        )

    @classmethod
    def get_level_text(cls, level: int) -> str:
        if level < len(cls.LEVELS):
            return cls.LEVELS[level]
        else:
            vollog.debug(f"Level {level} unknown")
            return str(level)

    @classmethod
    def get_facility_text(cls, facility: int) -> str:
        if facility < len(cls.FACILITIES):
            return cls.FACILITIES[facility]
        else:
            vollog.debug(f"Facility {facility} unknown")
            return str(facility)


class Kmsg_pre_3_5(ABCKmsg):
    """The kernel ring buffer (log_buf) is a char array that sequentially stores
    log lines, each separated by newline (LF) characters. i.e:

        <6>[ 9565.250411] line1!\\n<6>[ 9565.250412] line2\\n...

    """

    @classmethod
    def symtab_checks(cls, vmlinux) -> bool:
        return (
            vmlinux.has_symbol("log_end")
            and vmlinux.has_symbol("log_buf_len")
            and not vmlinux.has_symbol("log_first_idx")
            and not (
                vmlinux.has_type("log")
                and vmlinux.get_type("log").has_member("ts_nsec")
            )
        )

    def run(self) -> Iterator[Tuple[str, str, str, Optional[str], str]]:
        log_buf_ptr = self.vmlinux.object_from_symbol(symbol_name="log_buf")
        log_buf_len = self.vmlinux.object_from_symbol(symbol_name="log_buf_len")
        log_buf = utility.pointer_to_string(log_buf_ptr, count=log_buf_len)
        log_end = self.vmlinux.object_from_symbol(symbol_name="log_end")

        if log_end > log_buf_len:
            start = log_end - log_buf_len
            first_half = log_buf[start:]
            second_half = log_buf[:start]
            log_buf = first_half + second_half

        log_buf_lines = log_buf.splitlines()

        for log_buf_line in log_buf_lines:
            m = re.match(r"<(\d+)>\[\s*(\d+\.\d+)\]\s(.*?)$", log_buf_line)
            if not m:
                # If there was a wrap-around in the ring buffer, it will find
                # remnants at the top. As those remnants do not conform to the
                # expected line format, they are discarded
                continue

            level_facility_str, timestamp_str, line = m.groups()
            level_facility = int(level_facility_str)
            # The lower 3 bit are the log level, the rest are the log facility
            level = level_facility & 7
            facility = level_facility >> 3
            level_txt = self.get_level_text(level)
            facility_txt = self.get_facility_text(facility)
            caller = None
            yield facility_txt, level_txt, timestamp_str, caller, line


class Kmsg_3_5_to_3_11(ABCKmsg):
    """While 'log_buf' is declared as a pointer and '__log_buf' as a char array,
    it essentially holds an array of 'log' structs.
    """

    @classmethod
    def symtab_checks(cls, vmlinux) -> bool:
        return (
            vmlinux.has_type("log")
            and vmlinux.get_type("log").has_member("ts_nsec")
            and vmlinux.has_symbol("log_first_idx")
        )

    def _get_log_struct_name(self) -> str:
        return "log"

    def get_text_from_log(self, msg) -> Optional[str]:
        log_struct_name = self._get_log_struct_name()
        log_struct_size = self.vmlinux.get_type(log_struct_name).size
        msg_offset = msg.vol.offset + log_struct_size
        return self.get_string(msg_offset, msg.text_len)

    def get_log_lines(self, msg) -> Generator[str, None, None]:
        if msg.text_len > 0:
            text = self.get_text_from_log(msg)
            if text:
                yield from text.splitlines()

    def get_dict_lines(self, msg) -> Generator[str, None, None]:
        if msg.dict_len == 0:
            return

        log_struct_name = self._get_log_struct_name()
        log_struct_size = self.vmlinux.get_type(log_struct_name).size
        dict_offset = msg.vol.offset + log_struct_size + msg.text_len
        layer = self._context.layers[self.layer_name]
        try:
            dict_data = layer.read(dict_offset, msg.dict_len)
        except exceptions.InvalidAddressException:
            vollog.debug("Unable to read kmsg dict from 0x%x", dict_offset)
            return

        for chunk in dict_data.split(b"\x00"):
            yield " " + chunk.decode(encoding="utf8", errors="replace")

    def run(self) -> Iterator[Tuple[str, str, str, Optional[str], str]]:
        # First, the ring buffer size is determined in the kernel configuration
        # by CONFIG_LOG_BUF_SHIFT. This static buffer is held in the '__log_buf'
        # global variable, with 'log_buf' serving as a pointer to it.
        # The user can also update this size using 'log_buf_len' in the
        # kernel boot parameters. Additionally, in SMP systems with over 64 CPUs,
        # the ring buffer size dynamically allocates based on the number of CPUs,
        # following CONFIG_LOG_CPU_MAX_BUF_SHIFT.
        # In the last two cases mentioned above, the 'log_buf' pointer is
        # updated to this new buffer. The original static buffer in '__log_buf'
        # remains unused. Therefore, it is crucial to read from 'log_buf' rather
        # than '__log_buf'.

        # This can happen on kernels where log_buf is declared twice
        try:
            log_buf_ptr = self.vmlinux.object_from_symbol("log_buf")
        except exceptions.InvalidAddressException:
            vollog.debug("Unable to access `log_buf`. Bailing.")
            return

        log_buf_len = self.vmlinux.object_from_symbol("log_buf_len")

        log_first_idx = int(self.vmlinux.object_from_symbol("log_first_idx"))
        log_next_idx = int(self.vmlinux.object_from_symbol("log_next_idx"))

        log_struct_name = self._get_log_struct_name()

        cur_idx = log_first_idx
        if log_first_idx < log_next_idx:
            end_idx = log_next_idx
        else:
            end_idx = log_buf_len

        while cur_idx < end_idx:
            msg_offset = log_buf_ptr + cur_idx  # type: ignore
            msg = self.vmlinux.object(
                object_type=log_struct_name, offset=msg_offset, absolute=True
            )

            try:
                if msg.len == 0:
                    # As per kernel/printk.c:
                    # A length == 0 for the next message indicates a wrap-around to
                    # the beginning of the buffer.
                    cur_idx = 0
                    end_idx = log_next_idx
                else:
                    facility, level, timestamp, caller = self.get_prefix(msg)
                    level_txt = self.get_level_text(level)
                    facility_txt = self.get_facility_text(facility)

                    for line in self.get_log_lines(msg):
                        yield facility_txt, level_txt, timestamp, caller, line
                    for line in self.get_dict_lines(msg):
                        yield facility_txt, level_txt, timestamp, caller, line

                    cur_idx += msg.len
            except exceptions.InvalidAddressException:
                vollog.warning("Kmsg buffer msg length could not be read")
                return


class Kmsg_3_11_to_5_10(Kmsg_3_5_to_3_11):
    """Starting from version 3.11, the struct 'log' was renamed to 'printk_log'.
    While 'log_buf' is declared as a pointer and '__log_buf' as a char array,
    it essentially holds an array of 'printk_log' structs.
    """

    @classmethod
    def symtab_checks(cls, vmlinux) -> bool:
        return (
            not vmlinux.has_type("printk_ringbuffer")
            and vmlinux.has_type("printk_log")
            and vmlinux.get_type("printk_log").has_member("ts_nsec")
            and vmlinux.has_symbol("log_first_idx")
        )

    def _get_log_struct_name(self) -> str:
        return "printk_log"


class Kmsg_5_10_to_(ABCKmsg):
    """In 5.10 the kernel ring buffer implementation changed.
    Previously only one process should read /proc/kmsg and it is permanently
    open and periodically read by the syslog daemon.
    A high level structure 'printk_ringbuffer' was added to represent the printk
    ring buffer which actually contains two ring buffers. The descriptor ring
    'desc_ring' contains the records' metadata, text offsets and states.
    The data block ring 'text_data_ring' contains the records' text strings.
    A pointer to the high level structure is kept in the prb pointer which is
    initialized to a static ring buffer.

    .. code-block:: c

        static struct printk_ringbuffer *prb = &printk_rb_static;

    In SMP systems with more than 64 CPUs this ring buffer size is dynamically
    allocated according the number of CPUs based on the value of
    CONFIG_LOG_CPU_MAX_BUF_SHIFT. The prb pointer is updated consequently to
    this dynamic ring buffer in setup_log_buf().

    .. code-block:: c

        prb = &printk_rb_dynamic;

    Behind scenes, 'log_buf' is still used as external buffer.
    When the static 'printk_ringbuffer' struct is initialized, _DEFINE_PRINTKRB
    sets text_data_ring.data pointer to the address in 'log_buf' which points
    to the static buffer '__log_buf'.
    If a dynamic ring buffer takes place, setup_log_buf() sets
    text_data_ring.data of 'printk_rb_dynamic' to the new allocated external
    buffer via the 'prb_init' function.
    In that case, the original external static buffer in '__log_buf' and
    'printk_rb_static' are unused.

    .. code-block:: c

        new_log_buf = memblock_alloc(new_log_buf_len, LOG_ALIGN);
        prb_init(&printk_rb_dynamic, new_log_buf, ...);
        log_buf = new_log_buf;
        prb = &printk_rb_dynamic;

    See printk.c and printk_ringbuffer.c in kernel/printk/ folder for more
    details.
    """

    @classmethod
    def symtab_checks(cls, vmlinux) -> bool:
        return vmlinux.has_symbol("prb") and vmlinux.has_type("printk_ringbuffer")

    def get_text_result_from_data_ring(
        self, text_data_ring, desc, info
    ) -> Optional[TextResult]:
        try:
            text_data_sz = int(text_data_ring.size_bits)
            ring_size = 1 << text_data_sz
            data_addr = int(text_data_ring.data)
            begin = int(desc.text_blk_lpos.begin)
            next_lpos = int(desc.text_blk_lpos.next)
            text_len = int(info.text_len)
        except (
            AttributeError,
            TypeError,
            ValueError,
            exceptions.InvalidAddressException,
        ):
            vollog.debug("Unable to read printk text block metadata")
            return None

        layer = self._context.layers[self.layer_name]
        return read_text_block(
            layer,
            data_addr,
            ring_size,
            begin,
            next_lpos,
            self.long_unsigned_int_size,
            text_len,
        )

    def get_text_from_data_ring(self, text_data_ring, desc, info) -> Optional[str]:
        result = self.get_text_result_from_data_ring(text_data_ring, desc, info)
        if result is None:
            return None
        return result.text

    def get_log_lines(self, text_data_ring, desc, info) -> Generator[str, None, None]:
        text = self.get_text_from_data_ring(text_data_ring, desc, info)
        if text:
            yield from text.splitlines()

    def get_dict_lines(self, info) -> Generator[str, None, None]:
        dict_text = utility.array_to_string(info.dev_info.subsystem)
        if dict_text:
            yield f" SUBSYSTEM={dict_text}"

        dict_text = utility.array_to_string(info.dev_info.device)
        if dict_text:
            yield f" DEVICE={dict_text}"

    def _read_atomic(self, value) -> Optional[int]:
        try:
            return int(value.counter)
        except (
            AttributeError,
            TypeError,
            ValueError,
            exceptions.InvalidAddressException,
        ):
            try:
                return int(value)
            except (TypeError, ValueError, exceptions.InvalidAddressException):
                return None

    def _read_stable_atomic(self, parent, member: str) -> Optional[int]:
        try:
            first = self._read_atomic(getattr(parent, member))
            second = self._read_atomic(getattr(parent, member))
            if first == second:
                return second
            # A writer may have advanced the counter between our two reads.  A
            # third read gives us a value that is at least internally consistent.
            return self._read_atomic(getattr(parent, member))
        except (AttributeError, exceptions.InvalidAddressException):
            return None

    def _descriptor_state(self, desc) -> Optional[Tuple[int, DescStateEnum]]:
        try:
            counter = self._read_atomic(desc.state_var)
        except (AttributeError, exceptions.InvalidAddressException):
            return None
        if counter is None:
            return None
        bits = self.long_unsigned_int_size * 8
        return decode_state_var(counter, bits)

    def _gap_record(
        self,
        descriptor_id: Optional[int],
        state: str,
        status: str,
        message: str,
    ) -> KmsgRecord:
        return KmsgRecord(
            "unknown",
            "unknown",
            "-",
            None,
            message,
            seq=None,
            descriptor_id=descriptor_id,
            state=state,
            status=status,
        )

    def run_records(self) -> Iterator[KmsgRecord]:
        # static struct printk_ringbuffer *prb = &printk_rb_static;
        try:
            ringbuffers = self.vmlinux.object_from_symbol("prb").dereference()
        except exceptions.InvalidAddressException:
            vollog.warning("Unable to read the printk ringbuffer pointer")
            return

        desc_ring = ringbuffers.desc_ring
        text_data_ring = ringbuffers.text_data_ring
        try:
            desc_count = 1 << int(desc_ring.count_bits)
        except (AttributeError, ValueError, exceptions.InvalidAddressException):
            vollog.warning("Unable to determine the printk descriptor ring size")
            return

        if desc_count <= 0:
            return

        array_type = self.vmlinux.symbol_table_name + constants.BANG + "array"

        desc_arr = self._context.object(
            array_type,
            offset=desc_ring.descs,
            subtype=self.vmlinux.get_type("prb_desc"),
            count=desc_count,
            layer_name=self.layer_name,
        )

        info_arr = self._context.object(
            array_type,
            offset=desc_ring.infos,
            subtype=self.vmlinux.get_type("printk_info"),
            count=desc_count,
            layer_name=self.layer_name,
        )

        head_id = self._read_stable_atomic(desc_ring, "head_id")
        tail_id = self._read_stable_atomic(desc_ring, "tail_id")
        if head_id is None or tail_id is None:
            vollog.warning("Unable to read the printk descriptor ring bounds")
            return

        bits = self.long_unsigned_int_size * 8
        id_mask = (1 << bits) - 1
        distance = (head_id - tail_id) & id_mask

        # A tail id older than the ring can still be visible during a concurrent
        # wrap.  Only the newest desc_count IDs can possibly still be present.
        if distance > desc_count:
            tail_id = (head_id - desc_count) & id_mask
            distance = desc_count

        previous_seq = None
        for index in range(distance):
            cur_id = (tail_id + index) & id_mask
            slot = cur_id % desc_count

            try:
                desc = desc_arr[slot]  # type: ignore
                desc_state = self._descriptor_state(desc)
            except exceptions.InvalidAddressException:
                desc = None
                desc_state = None

            if desc_state is None:
                yield self._gap_record(
                    cur_id,
                    "unreadable",
                    "gap",
                    f"<GAP:descriptor {cur_id} state unreadable>",
                )
                continue

            extra_id, state = desc_state
            if extra_id != cur_id:
                yield self._gap_record(
                    cur_id,
                    state.name.replace("desc_", ""),
                    "gap",
                    f"<GAP:descriptor {cur_id} contains stale slot id {extra_id}>",
                )
                continue

            if state not in (
                DescStateEnum.desc_committed,
                DescStateEnum.desc_finalized,
            ):
                yield self._gap_record(
                    cur_id,
                    state.name.replace("desc_", ""),
                    "unconfirmed",
                    f"<GAP:descriptor {cur_id} is {state.name.replace('desc_', '')} (not committed)>",
                )
                continue

            try:
                info = info_arr[slot]  # type: ignore
                try:
                    seq = int(info.seq)
                except AttributeError:
                    # Kernels without printk_info.seq still have a logical
                    # descriptor ID, which preserves ordering even though it is
                    # not the sequence number exposed by the guest.
                    seq = cur_id
                facility, level, timestamp, caller = self.get_prefix(info)
                text_result = self.get_text_result_from_data_ring(
                    text_data_ring, desc, info
                )
            except (
                AttributeError,
                TypeError,
                ValueError,
                exceptions.InvalidAddressException,
            ):
                yield self._gap_record(
                    cur_id,
                    state.name.replace("desc_", ""),
                    "unreadable",
                    f"<GAP:descriptor {cur_id} metadata unreadable>",
                )
                continue

            # Re-check after reading the payload.  If the writer reused the
            # descriptor while we were sampling it, the text is not confirmable.
            try:
                desc_state_after = self._descriptor_state(desc)
            except exceptions.InvalidAddressException:
                desc_state_after = None

            if desc_state_after is None:
                yield self._gap_record(
                    cur_id,
                    "unreadable",
                    "gap",
                    f"<GAP:descriptor {cur_id} changed while being read>",
                )
                continue

            extra_id_after, state_after = desc_state_after
            if extra_id_after != cur_id or state_after not in (
                DescStateEnum.desc_committed,
                DescStateEnum.desc_finalized,
            ):
                yield self._gap_record(
                    cur_id,
                    state_after.name.replace("desc_", ""),
                    "unconfirmed",
                    f"<GAP:descriptor {cur_id} was not confirmed at snapshot time>",
                )
                continue

            if previous_seq is not None and seq > previous_seq + 1:
                yield self._gap_record(
                    cur_id,
                    state_after.name.replace("desc_", ""),
                    "gap",
                    f"<GAP:missing sequence {previous_seq + 1}-{seq - 1}>",
                )
            previous_seq = seq

            level_txt = self.get_level_text(level)
            facility_txt = self.get_facility_text(facility)

            if text_result is None:
                status = "unreadable"
                yield KmsgRecord(
                    facility_txt,
                    level_txt,
                    timestamp,
                    caller,
                    f"<GAP:descriptor {cur_id} text block unreadable>",
                    seq=seq,
                    descriptor_id=cur_id,
                    state=state_after.name.replace("desc_", ""),
                    status=status,
                )
            else:
                status = "confirmed" if text_result.complete else "partial"
                lines = text_result.text.splitlines()

                for line in lines:
                    yield KmsgRecord(
                        facility_txt,
                        level_txt,
                        timestamp,
                        caller,
                        line,
                        seq=seq,
                        descriptor_id=cur_id,
                        state=state_after.name.replace("desc_", ""),
                        status=status,
                        gaps=text_result.gaps,
                    )

            try:
                for line in self.get_dict_lines(info):
                    yield KmsgRecord(
                        facility_txt,
                        level_txt,
                        timestamp,
                        caller,
                        line,
                        seq=seq,
                        descriptor_id=cur_id,
                        state=state_after.name.replace("desc_", ""),
                        status=status,
                        gaps=text_result.gaps if text_result else (),
                    )
            except exceptions.InvalidAddressException:
                yield self._gap_record(
                    cur_id,
                    state_after.name.replace("desc_", ""),
                    "gap",
                    f"<GAP:descriptor {cur_id} dictionary metadata unreadable>",
                )

    def run(self) -> Iterator[Tuple[str, str, str, Optional[str], str]]:
        """Legacy view: only records that are confirmed at snapshot time."""

        for record in self.run_records():
            if record.status in ("gap", "unconfirmed"):
                continue
            yield record.as_legacy_tuple()


class Kmsg(interfaces.plugins.PluginInterface):
    """Kernel log buffer reader.

    On 5.10 and later kernels the printk descriptor ring stores a logical
    sequence number for each record.  The default view exposes that sequence,
    the descriptor state, and whether the text was fully readable.  Use
    ``--legacy`` for the original five-column view.
    """

    _required_framework_version = (2, 6, 0)

    _version = (2, 1, 0)

    @classmethod
    def get_requirements(cls) -> List[interfaces.configuration.RequirementInterface]:
        return [
            requirements.ModuleRequirement(
                name="kernel",
                description="Linux kernel",
                architectures=["Intel32", "Intel64"],
            ),
            requirements.IntRequirement(
                name="tail",
                description="Only show the last N confirmed records (0 shows all)",
                default=0,
                optional=True,
            ),
            requirements.IntRequirement(
                name="limit",
                description="Alias for --tail",
                default=0,
                optional=True,
            ),
            requirements.IntRequirement(
                name="count",
                description="Alias for --tail",
                default=0,
                optional=True,
            ),
            requirements.BooleanRequirement(
                name="legacy",
                description="Use the original five-column output",
                default=False,
                optional=True,
            ),
        ]

    def _tail_count(self) -> int:
        values = []
        for name in ("tail", "limit", "count"):
            try:
                values.append(int(self.config.get(name, 0)))
            except (TypeError, ValueError):
                continue
        return max(values, default=0)

    def _legacy_generator(
        self, tail: int
    ) -> Iterator[Tuple[int, Tuple[str, str, str, Optional[str], str]]]:
        source = ABCKmsg.run_all(context=self.context, config=self.config)
        if tail > 0:
            source = deque(source, maxlen=tail)
        for facility, level, timestamp, caller, line in source:
            yield (
                0,
                (
                    facility,
                    level,
                    timestamp,
                    caller or renderers.NotAvailableValue(),
                    line,
                ),
            )

    def _generator(
        self,
    ) -> Iterator[Tuple[int, Tuple[object, ...]]]:
        if self.config.get("legacy", False):
            yield from self._legacy_generator(self._tail_count())
            return

        source = ABCKmsg.run_all_records(context=self.context, config=self.config)
        tail = self._tail_count()
        if tail > 0:
            confirmed = deque(maxlen=tail)
            for record in source:
                if record.status in ("confirmed", "partial", "unreadable"):
                    confirmed.append(record)
            source = confirmed

        for record in source:
            lines = record.line.splitlines()
            if not lines:
                lines = [""]
            for line in lines:
                yield (
                    0,
                    (
                        record.seq
                        if record.seq is not None
                        else renderers.NotAvailableValue(),
                        record.facility,
                        record.level,
                        record.timestamp,
                        record.caller or renderers.NotAvailableValue(),
                        record.state,
                        record.status,
                        line,
                    ),
                )

    def run(self):
        if not self.context.symbol_space.verify_table_versions(
            "dwarf2json", lambda version, _: (not version) or version > (0, 4, 1)
        ):
            vollog.info(
                "Invalid symbol table, please ensure the ISF table produced by dwarf2json was produced using a version > 0.4.1"
            )
            return

        if self.config.get("legacy", False):
            return renderers.TreeGrid(
                [
                    ("facility", str),
                    ("level", str),
                    ("timestamp", str),
                    ("caller", str),
                    ("line", str),
                ],
                self._generator(),
            )  # type: ignore

        return renderers.TreeGrid(
            [
                ("seq", int),
                ("facility", str),
                ("level", str),
                ("timestamp", str),
                ("caller", str),
                ("state", str),
                ("status", str),
                ("line", str),
            ],
            self._generator(),
        )  # type: ignore
