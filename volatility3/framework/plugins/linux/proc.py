# This file is Copyright 2019 Volatility Foundation and licensed under the Volatility Software License 1.0
# which is available at https://www.volatilityfoundation.org/license/vsl-v1.0
#
"""A module containing a collection of plugins that produce data typically
found in Linux's /proc file system."""

import dataclasses
import logging
from typing import Callable, Dict, Generator, List, Optional, Tuple, Type

from volatility3.framework import renderers, interfaces, exceptions
from volatility3.framework.configuration import requirements
from volatility3.framework.interfaces import plugins
from volatility3.framework.objects import utility
from volatility3.framework.renderers import format_hints
from volatility3.plugins.linux import pslist

vollog = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class PageResolution:
    """The outcome of translating one target virtual page in one process."""

    mapping: str
    physical_address: Optional[int] = None
    pfn: Optional[int] = None
    page_size: Optional[int] = None
    detail: str = ""


@dataclasses.dataclass(frozen=True)
class PageObservation:
    """A resolved (or unresolved) page for one PID at one virtual address."""

    pid: int
    process: str
    address: int
    resolution: PageResolution


class Maps(plugins.PluginInterface):
    """Lists all memory maps for all processes."""

    _required_framework_version = (2, 0, 0)
    _version = (1, 0, 3)

    MAXSIZE_DEFAULT = 1024 * 1024 * 1024  # 1 Gb

    @classmethod
    def get_requirements(cls):
        # Since we're calling the plugin, make sure we have the plugin's requirements
        return [
            requirements.ModuleRequirement(
                name="kernel",
                description="Linux kernel",
                architectures=["Intel32", "Intel64"],
            ),
            requirements.VersionRequirement(
                name="pslist", component=pslist.PsList, version=(4, 0, 0)
            ),
            requirements.ListRequirement(
                name="pid",
                description="Filter on specific process IDs",
                element_type=int,
                optional=True,
            ),
            requirements.BooleanRequirement(
                name="dump",
                description="Extract listed memory segments",
                default=False,
                optional=True,
            ),
            requirements.ListRequirement(
                name="address",
                description="Process virtual memory addresses to include "
                "(all other VMA sections are excluded). This can be any "
                "virtual address within the VMA section.",
                element_type=int,
                optional=True,
            ),
            requirements.IntRequirement(
                name="maxsize",
                description="Maximum size for dumped VMA sections "
                "(all the bigger sections will be ignored)",
                default=cls.MAXSIZE_DEFAULT,
                optional=True,
            ),
        ]

    @classmethod
    def list_vmas(
        cls,
        task: interfaces.objects.ObjectInterface,
        filter_func: Callable[[interfaces.objects.ObjectInterface], bool] = lambda _: (
            True
        ),
    ) -> Generator[interfaces.objects.ObjectInterface, None, None]:
        """Lists the Virtual Memory Areas of a specific process.

        Args:
            task: task object from which to list the vma
            filter_func: Function to take a vma and return False if it should be filtered out

        Returns:
            Yields vmas based on the task and filtered based on the filter function
        """
        mm_pointer = task.mm
        if not mm_pointer:
            vollog.debug(
                f"Excluded pid {task.pid} as there is no mm member. It is likely a kernel thread"
            )
            return

        if not mm_pointer.is_readable():
            vollog.error(f"Task {task.pid} has an invalid mm member")
            return

        for vma in mm_pointer.get_vma_iter():
            if filter_func(vma):
                yield vma
            else:
                vollog.debug(
                    f"Excluded vma at offset {vma.vol.offset:#x} for pid {task.pid} due to filter_func"
                )

    @classmethod
    def vma_dump(
        cls,
        context: interfaces.context.ContextInterface,
        task: interfaces.objects.ObjectInterface,
        vm_start: int,
        vm_end: int,
        open_method: Type[interfaces.plugins.FileHandlerInterface],
        maxsize: int = MAXSIZE_DEFAULT,
    ) -> Optional[interfaces.plugins.FileHandlerInterface]:
        """Extracts the complete data for VMA as a FileInterface.

        Args:
            context: The context to retrieve required elements (layers, symbol tables) from
            task: an task_struct instance
            vm_start: The start virtual address from the vma to dump
            vm_end: The end virtual address from the vma to dump
            open_method: class to provide context manager for opening the file
            maxsize: Max size of VMA section (default MAXSIZE_DEFAULT)

        Returns:
            An open FileInterface object containing the complete data for the task or None in the case of failure
        """
        pid = task.pid

        try:
            proc_layer_name = task.add_process_layer()
        except exceptions.InvalidAddressException as excp:
            vollog.debug(
                f"Process {pid}: invalid address {excp.invalid_address} in layer {excp.layer_name}"
            )
            return None
        vm_size = vm_end - vm_start

        # check if vm_size is negative, this should never happen.
        if vm_size < 0:
            vollog.warning(
                f"Skip virtual memory dump for pid {pid} between {vm_start:#x}-{vm_end:#x} as {vm_size} is negative."
            )
            return None
        # check if vm_size is larger than the maxsize limit, and therefore is not saved out.
        if maxsize <= vm_size:
            vollog.warning(
                f"Skip virtual memory dump for pid {pid} between {vm_start:#x}-{vm_end:#x} as {vm_size} is larger than maxsize limit of {maxsize}"
            )
            return None
        proc_layer = context.layers[proc_layer_name]
        file_name = f"pid.{pid}.vma.{vm_start:#x}-{vm_end:#x}.dmp"
        try:
            file_handle = open_method(file_name)
            chunk_size = 1024 * 1024 * 10
            offset = vm_start
            while offset < vm_start + vm_size:
                to_read = min(chunk_size, vm_start + vm_size - offset)
                data = proc_layer.read(offset, to_read, pad=True)
                file_handle.write(data)
                offset += to_read
        except Exception as excp:
            vollog.debug(f"Unable to dump virtual memory {file_name}: {excp}")
            return None
        return file_handle

    def _generator(self, tasks):
        # build filter for addresses if required
        address_list = self.config.get("address", None)
        if not address_list:
            # do not filter as no address_list was supplied
            def vma_filter_func(_):
                return True

        else:
            # filter for any vm_start that matches the supplied address config
            def vma_filter_function(x: interfaces.objects.ObjectInterface) -> bool:
                addrs_in_vma = [
                    addr for addr in address_list if x.vm_start <= addr <= x.vm_end
                ]

                # if any of the user supplied addresses would fall within this vma return true
                return bool(addrs_in_vma)

            vma_filter_func = vma_filter_function

        for task in tasks:
            if not (task.mm and task.mm.is_readable()):
                continue
            name = utility.array_to_string(task.comm)

            for vma in self.list_vmas(task, filter_func=vma_filter_func):
                flags = vma.get_protection()
                page_offset = vma.get_page_offset()

                inode_num = None
                try:
                    dentry = vma.vm_file.get_dentry()
                    inode_ptr = dentry.d_inode
                    inode_num = inode_ptr.i_ino
                    major = inode_ptr.i_sb.major
                    minor = inode_ptr.i_sb.minor
                except exceptions.InvalidAddressException:
                    if not inode_num:
                        inode_num = 0
                    major = 0
                    minor = 0

                path = vma.get_name(self.context, task)

                file_output = "Disabled"
                if self.config["dump"]:
                    file_output = "Error outputting file"
                    try:
                        vm_start = vma.vm_start
                        vm_end = vma.vm_end
                    except AttributeError:
                        vollog.debug(
                            f"Unable to find the vm_start and vm_end for vma at {vma.vol.offset:#x} for pid {task.pid}"
                        )
                        vm_start = None
                        vm_end = None
                    if vm_start and vm_end:
                        # only attempt to dump the memory if we have vm_start and vm_end
                        file_handle = self.vma_dump(
                            self.context,
                            task,
                            vm_start,
                            vm_end,
                            self.open,
                            self.config["maxsize"],
                        )

                        if file_handle:
                            file_handle.close()
                            file_output = file_handle.preferred_filename
                yield (
                    0,
                    (
                        task.pid,
                        name,
                        format_hints.Hex(vma.vm_start),
                        format_hints.Hex(vma.vm_end),
                        flags,
                        format_hints.Hex(page_offset),
                        major,
                        minor,
                        inode_num,
                        path or renderers.NotAvailableValue(),
                        file_output,
                    ),
                )

    def run(self):
        filter_func = pslist.PsList.create_pid_filter(self.config.get("pid", None))

        return renderers.TreeGrid(
            [
                ("PID", int),
                ("Process", str),
                ("Start", format_hints.Hex),
                ("End", format_hints.Hex),
                ("Flags", str),
                ("PgOff", format_hints.Hex),
                ("Major", int),
                ("Minor", int),
                ("Inode", int),
                ("File Path", str),
                ("File output", str),
            ],
            self._generator(
                pslist.PsList.list_tasks(
                    self.context, self.config["kernel"], filter_func=filter_func
                )
            ),
        )


class PageFrames(plugins.PluginInterface):
    """Reports the page frame used for specific virtual pages in selected processes.

    This plugin resolves only the requested virtual pages.  It does not walk
    each process's complete VMA or page-table hierarchy.  The frame relation
    is a same-image observation: page frame numbers from separate memory
    captures are not comparable because firmware and the guest may assign
    them differently.  A PID missing from this image is reported as
    ``process-not-found`` and is never filled in from an earlier snapshot.

    ``Mapping`` describes the evidence for one PID: ``present``,
    ``not-resident``, ``missing-page-table``, ``no-mm``,
    ``no-process-layer``, ``invalid-address``, or ``process-not-found``.
    ``Relation`` is computed across the selected PIDs for the same virtual
    page: ``shared``, ``split``, ``not-resident``, or ``unconfirmed``.
    """

    _required_framework_version = (2, 0, 0)
    _version = (1, 0, 0)

    DEFAULT_PAGE_SIZE = 0x1000

    MAPPING_PRESENT = "present"
    MAPPING_NOT_RESIDENT = "not-resident"
    MAPPING_MISSING_PAGE_TABLE = "missing-page-table"
    MAPPING_INVALID_ADDRESS = "invalid-address"
    MAPPING_NO_MM = "no-mm"
    MAPPING_NO_PROCESS_LAYER = "no-process-layer"
    MAPPING_PROCESS_NOT_FOUND = "process-not-found"

    RELATION_SHARED = "shared"
    RELATION_SPLIT = "split"
    RELATION_NOT_RESIDENT = "not-resident"
    RELATION_UNCONFIRMED = "unconfirmed"

    @classmethod
    def get_requirements(cls) -> List[interfaces.configuration.RequirementInterface]:
        return [
            requirements.ModuleRequirement(
                name="kernel",
                description="Linux kernel",
                architectures=["Intel32", "Intel64"],
            ),
            requirements.VersionRequirement(
                name="pslist", component=pslist.PsList, version=(4, 0, 0)
            ),
            requirements.ListRequirement(
                name="pid",
                description="Process IDs whose target pages should be compared",
                element_type=int,
                optional=False,
            ),
            requirements.ListRequirement(
                name="address",
                description="Virtual addresses of the pages to resolve",
                element_type=int,
                optional=False,
            ),
        ]

    @classmethod
    def _page_base(cls, address: int, page_size: int = DEFAULT_PAGE_SIZE) -> int:
        return address - (address % page_size)

    @classmethod
    def resolve_page(
        cls,
        process_layer: interfaces.layers.TranslationLayerInterface,
        address: int,
    ) -> PageResolution:
        """Resolve one virtual page without enumerating any process memory ranges."""
        page_base = cls._page_base(address, process_layer.page_size)
        try:
            physical, mapped_size, _ = process_layer._translate(page_base)
        except exceptions.SwappedInvalidAddressException as exc:
            return PageResolution(
                mapping=cls.MAPPING_NOT_RESIDENT,
                detail=f"swapped page at {exc.swap_offset:#x}",
            )
        except exceptions.PagedInvalidAddressException as exc:
            detail = str(exc)
            if "outside virtual address range" in detail:
                mapping = cls.MAPPING_INVALID_ADDRESS
            elif exc.invalid_bits > process_layer.page_shift:
                # A valid parent entry whose table bytes are absent from the
                # capture is different from a range whose parent entry is
                # simply not present.  Only the former is missing page-table
                # evidence; a non-present entry remains an unmapped range.
                try:
                    entry_valid = process_layer._page_is_valid(exc.entry)
                except (AttributeError, TypeError):
                    entry_valid = False
                mapping = (
                    cls.MAPPING_MISSING_PAGE_TABLE
                    if entry_valid
                    else cls.MAPPING_NOT_RESIDENT
                )
            else:
                mapping = cls.MAPPING_NOT_RESIDENT
            return PageResolution(mapping=mapping, detail=detail)
        except exceptions.InvalidAddressException as exc:
            return PageResolution(
                mapping=cls.MAPPING_INVALID_ADDRESS,
                detail=str(exc),
            )

        physical_page = cls._page_base(physical, process_layer.page_size)
        pfn = physical >> process_layer.page_shift
        return PageResolution(
            mapping=cls.MAPPING_PRESENT,
            physical_address=physical_page,
            pfn=pfn,
            page_size=mapped_size,
            detail=f"translated through a {mapped_size}-byte mapping",
        )

    @classmethod
    def classify_relation(
        cls, observations: List[PageObservation]
    ) -> Tuple[str, str]:
        """Classify frame sharing for one virtual page across selected PIDs."""
        if not observations:
            return cls.RELATION_UNCONFIRMED, "no selected process"

        resolved = [
            observation
            for observation in observations
            if observation.resolution.pfn is not None
        ]
        pfns = {observation.resolution.pfn for observation in resolved}

        if len(pfns) > 1:
            return (
                cls.RELATION_SPLIT,
                f"{len(pfns)} distinct frames among "
                f"{len(resolved)}/{len(observations)} resolved processes "
                "(same image)",
            )

        if resolved and len(resolved) == len(observations):
            return (
                cls.RELATION_SHARED,
                f"same frame 0x{next(iter(pfns)):x} in "
                f"{len(resolved)}/{len(observations)} processes (same image)",
            )

        if all(
            observation.resolution.mapping == cls.MAPPING_NOT_RESIDENT
            for observation in observations
        ):
            return (
                cls.RELATION_NOT_RESIDENT,
                "the page is not resident in any selected process",
            )

        mappings = ", ".join(
            f"{observation.pid}:{observation.resolution.mapping}"
            for observation in observations
        )
        return (
            cls.RELATION_UNCONFIRMED,
            f"{len(resolved)}/{len(observations)} resolved ({mappings})",
        )

    @staticmethod
    def _task_name(task: interfaces.objects.ObjectInterface) -> str:
        try:
            return utility.array_to_string(task.comm)
        except exceptions.InvalidAddressException:
            return "<unreadable>"

    def _observe_page(
        self,
        pid: int,
        task: Optional[interfaces.objects.ObjectInterface],
        address: int,
    ) -> PageObservation:
        if task is None:
            return PageObservation(
                pid=pid,
                process="<not found>",
                address=address,
                resolution=PageResolution(
                    mapping=self.MAPPING_PROCESS_NOT_FOUND,
                    detail="the PID is not present in this image",
                ),
            )

        name = self._task_name(task)
        try:
            mm = task.mm
        except exceptions.InvalidAddressException:
            mm = None

        if not mm or not mm.is_readable():
            return PageObservation(
                pid=pid,
                process=name,
                address=address,
                resolution=PageResolution(
                    mapping=self.MAPPING_NO_MM,
                    detail="the task has no readable memory manager",
                ),
            )

        process_layer_name = task.add_process_layer()
        if process_layer_name is None:
            return PageObservation(
                pid=pid,
                process=name,
                address=address,
                resolution=PageResolution(
                    mapping=self.MAPPING_NO_PROCESS_LAYER,
                    detail="the process page map could not be constructed",
                ),
            )

        process_layer = self.context.layers[process_layer_name]
        return PageObservation(
            pid=pid,
            process=name,
            address=self._page_base(address, process_layer.page_size),
            resolution=self.resolve_page(process_layer, address),
        )

    def _generator(self, tasks):
        requested_pids = list(self.config["pid"])
        addresses = list(dict.fromkeys(self.config["address"]))
        tasks_by_pid: Dict[int, interfaces.objects.ObjectInterface] = {}
        for task in tasks:
            pid = task.pid
            if pid in requested_pids and pid not in tasks_by_pid:
                tasks_by_pid[pid] = task

        for address in addresses:
            page_base = self._page_base(address)
            observations = [
                self._observe_page(pid, tasks_by_pid.get(pid), page_base)
                for pid in requested_pids
            ]
            relation, relation_detail = self.classify_relation(observations)

            for observation in observations:
                resolution = observation.resolution
                yield (
                    0,
                    (
                        observation.pid,
                        observation.process,
                        format_hints.Hex(observation.address),
                        (
                            format_hints.Hex(resolution.physical_address)
                            if resolution.physical_address is not None
                            else renderers.NotAvailableValue()
                        ),
                        (
                            format_hints.Hex(resolution.pfn)
                            if resolution.pfn is not None
                            else renderers.NotAvailableValue()
                        ),
                        (
                            format_hints.Hex(resolution.page_size)
                            if resolution.page_size is not None
                            else renderers.NotAvailableValue()
                        ),
                        resolution.mapping,
                        relation,
                        relation_detail,
                        resolution.detail,
                    ),
                )

    def run(self):
        filter_func = pslist.PsList.create_pid_filter(self.config["pid"])

        return renderers.TreeGrid(
            [
                ("PID", int),
                ("Process", str),
                ("VirtualAddress", format_hints.Hex),
                ("PhysicalAddress", format_hints.Hex),
                ("PFN", format_hints.Hex),
                ("PageSize", format_hints.Hex),
                ("Mapping", str),
                ("Relation", str),
                ("RelationDetail", str),
                ("Detail", str),
            ],
            self._generator(
                pslist.PsList.list_tasks(
                    self.context, self.config["kernel"], filter_func=filter_func
                )
            ),
        )
