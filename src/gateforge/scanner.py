"""Three-group one-hot probe scanner with fault recovery.

The scanner keeps the scan order and rate of a plain rotating one-hot machine when no
fault is injected.  An illegal state (two or more bits set, or an all-zero state) is
reported once, the external probe selection is forced to zero, and a fixed recovery
sequence reloads the explicit entry state.

Samples use a small ready/valid protocol.  Every sample is tagged with a group number
and an epoch.  An epoch is advanced on every new fault, so a response belonging to a
pre-fault session can never be accepted by a post-recovery session.
"""

from gateforge.core import Expression
from gateforge.dsl import _else, _elseif, _if, always, cond, const, reg, wire


SCAN_STATE_WIDTH = 3
SCAN_GROUP_WIDTH = 2
EPOCH_WIDTH = 4
FSM_WIDTH = 2

ENTRY_STATE = 1
ENTRY_GROUP = 0

FSM_RUN = 0
FSM_REQUEST = 1
FSM_RESPONSE = 2
FSM_RECOVER = 3


def _OneHot3(value: Expression) -> Expression:
    """Return true only for the three legal one-hot encodings."""
    return ((value == const(1, SCAN_STATE_WIDTH))
            | (value == const(2, SCAN_STATE_WIDTH))
            | (value == const(4, SCAN_STATE_WIDTH)))


def _NextState(value: Expression) -> Expression:
    return cond(value == const(1, SCAN_STATE_WIDTH), const(2, SCAN_STATE_WIDTH),
                cond(value == const(2, SCAN_STATE_WIDTH), const(4, SCAN_STATE_WIDTH),
                     const(1, SCAN_STATE_WIDTH)))


def _GroupOfState(value: Expression) -> Expression:
    return cond(value == const(1, SCAN_STATE_WIDTH), const(0, SCAN_GROUP_WIDTH),
                cond(value == const(2, SCAN_STATE_WIDTH), const(1, SCAN_GROUP_WIDTH),
                     const(2, SCAN_GROUP_WIDTH)))


def _NextGroup(value: Expression) -> Expression:
    return cond(value == const(1, SCAN_STATE_WIDTH), const(1, SCAN_GROUP_WIDTH),
                cond(value == const(2, SCAN_STATE_WIDTH), const(2, SCAN_GROUP_WIDTH),
                     const(0, SCAN_GROUP_WIDTH)))


def _MatchSample(responseValid: Expression,
                 responseEpoch: Expression,
                 responseGroup: Expression,
                 sampleEpoch: Expression,
                 sampleGroup: Expression) -> Expression:
    return (responseValid
            & (responseEpoch == sampleEpoch)
            & (responseGroup == sampleGroup))


def ThreeStateScannerModule():
    """Build the synthesizable three-state probe scanner.

    Legal scan states are ``001``, ``010`` and ``100``.  ``state_load`` is a test and
    service hook which replaces the current state with ``state_snapshot``.  Loading
    an illegal snapshot is treated exactly like detecting an illegal state.
    """

    clk = wire("clk").input.port
    rst = wire("rst").input.port
    enable = wire("enable").input.port

    stateLoad = wire("state_load").input.port
    stateSnapshot = wire("state_snapshot", SCAN_STATE_WIDTH).input.port

    sampleReady = wire("sample_ready").input.port
    responseValid = wire("response_valid").input.port
    responseEpoch = wire("response_epoch", EPOCH_WIDTH).input.port
    responseGroup = wire("response_group", SCAN_GROUP_WIDTH).input.port

    probeSelect = wire("probe_select", SCAN_STATE_WIDTH).output.port
    debugState = wire("debug_state", SCAN_STATE_WIDTH).output.port
    stateValid = wire("state_valid").output.port

    fault = reg("fault").output.port
    faultActive = reg("fault_active").output.port
    recovering = wire("recovering").output.port
    recovered = reg("recovered").output.port

    sampleValid = reg("sample_valid").output.port
    sampleGroup = reg("sample_group", SCAN_GROUP_WIDTH).output.port
    sampleEpoch = reg("sample_epoch", EPOCH_WIDTH).output.port

    recordValid = reg("record_valid").output.port
    recordGroup = reg("record_group", SCAN_GROUP_WIDTH).output.port
    recordEpoch = reg("record_epoch", EPOCH_WIDTH).output.port
    recordStatus = reg("record_status").output.port
    staleResponse = reg("stale_response").output.port

    state = reg("state", SCAN_STATE_WIDTH)
    epoch = reg("epoch", EPOCH_WIDTH)
    fsm = reg("fsm", FSM_WIDTH)
    recoveryPhase = reg("recovery_phase")

    waitingGroup = reg("waiting_group", SCAN_GROUP_WIDTH)
    waitingEpoch = reg("waiting_epoch", EPOCH_WIDTH)

    stateIsValid = wire()
    stateIsValid <<= _OneHot3(state)
    snapshotIsValid = wire()
    snapshotIsValid <<= _OneHot3(stateSnapshot)

    nextState = wire(SCAN_STATE_WIDTH)
    nextState <<= _NextState(state)
    currentGroup = wire(SCAN_GROUP_WIDTH)
    currentGroup <<= _GroupOfState(state)
    nextGroup = wire(SCAN_GROUP_WIDTH)
    nextGroup <<= _NextGroup(state)

    fsmRun = wire()
    fsmRun <<= fsm == const(FSM_RUN, FSM_WIDTH)
    fsmRequest = wire()
    fsmRequest <<= fsm == const(FSM_REQUEST, FSM_WIDTH)
    fsmResponse = wire()
    fsmResponse <<= fsm == const(FSM_RESPONSE, FSM_WIDTH)
    fsmRecover = wire()
    fsmRecover <<= fsm == const(FSM_RECOVER, FSM_WIDTH)

    responseMatchesPending = wire()
    responseMatchesPending <<= _MatchSample(
        responseValid, responseEpoch, responseGroup, sampleEpoch, sampleGroup)
    responseMatchesWaiting = wire()
    responseMatchesWaiting <<= _MatchSample(
        responseValid, responseEpoch, responseGroup, waitingEpoch, waitingGroup)
    responseMatchesNow = wire()
    responseMatchesNow <<= (
        (fsmRequest & sampleReady & responseMatchesPending)
        | (fsmResponse & responseMatchesWaiting))
    responseIsStale = wire()
    responseIsStale <<= responseValid & ~responseMatchesNow

    # The external probe port is safe by construction.  It is zero while the scan
    # state is illegal, while recovery is in progress, and while normal scan is off.
    probeSelect <<= cond(stateIsValid & enable & ~fsmRecover,
                         state, const(0, SCAN_STATE_WIDTH))
    debugState <<= state
    stateValid <<= stateIsValid
    recovering <<= fsmRecover

    with always(clk.posedge):
        fault <<= 0
        recovered <<= 0
        recordValid <<= 0
        staleResponse <<= responseIsStale

        with _if(rst):
            state <<= const(ENTRY_STATE, SCAN_STATE_WIDTH)
            epoch <<= const(0, EPOCH_WIDTH)
            fsm <<= const(FSM_RUN, FSM_WIDTH)
            recoveryPhase <<= 0
            faultActive <<= 0
            sampleValid <<= 0
            sampleGroup <<= const(ENTRY_GROUP, SCAN_GROUP_WIDTH)
            sampleEpoch <<= const(0, EPOCH_WIDTH)
            waitingGroup <<= const(ENTRY_GROUP, SCAN_GROUP_WIDTH)
            waitingEpoch <<= const(0, EPOCH_WIDTH)
            recordGroup <<= const(ENTRY_GROUP, SCAN_GROUP_WIDTH)
            recordEpoch <<= const(0, EPOCH_WIDTH)
            recordStatus <<= 0

        with _else():
            with _if(stateLoad):
                with _if(snapshotIsValid):
                    # A valid service snapshot is a clean restart.  Any in-flight
                    # sample is completed rather than silently discarded, and the
                    # epoch advances so its response cannot enter the new session.
                    with _if(fsmRequest | fsmResponse):
                        epoch <<= epoch + const(1, EPOCH_WIDTH)
                    with _if(fsmRequest):
                        recordValid <<= 1
                        recordGroup <<= sampleGroup
                        recordEpoch <<= sampleEpoch
                        recordStatus <<= 1
                    with _elseif(fsmResponse):
                        recordValid <<= 1
                        recordGroup <<= waitingGroup
                        recordEpoch <<= waitingEpoch
                        recordStatus <<= 1
                    sampleValid <<= 0
                    state <<= stateSnapshot
                    fsm <<= const(FSM_RUN, FSM_WIDTH)
                    recoveryPhase <<= 0
                    faultActive <<= 0

                with _else():
                    with _if(~faultActive):
                        fault <<= 1
                        faultActive <<= 1
                        epoch <<= epoch + const(1, EPOCH_WIDTH)
                    with _if(fsmRequest):
                        recordValid <<= 1
                        recordGroup <<= sampleGroup
                        recordEpoch <<= sampleEpoch
                        recordStatus <<= 1
                    with _elseif(fsmResponse):
                        recordValid <<= 1
                        recordGroup <<= waitingGroup
                        recordEpoch <<= waitingEpoch
                        recordStatus <<= 1
                    sampleValid <<= 0
                    state <<= stateSnapshot
                    fsm <<= const(FSM_RECOVER, FSM_WIDTH)
                    recoveryPhase <<= 0

            with _elseif(~stateIsValid & ~faultActive):
                # Fallback for an illegal state which did not arrive through the
                # snapshot port.  The notification is latched until recovery.
                fault <<= 1
                faultActive <<= 1
                epoch <<= epoch + const(1, EPOCH_WIDTH)
                with _if(fsmRequest):
                    recordValid <<= 1
                    recordGroup <<= sampleGroup
                    recordEpoch <<= sampleEpoch
                    recordStatus <<= 1
                with _elseif(fsmResponse):
                    recordValid <<= 1
                    recordGroup <<= waitingGroup
                    recordEpoch <<= waitingEpoch
                    recordStatus <<= 1
                sampleValid <<= 0
                fsm <<= const(FSM_RECOVER, FSM_WIDTH)
                recoveryPhase <<= 0

            with _elseif(fsmRecover):
                with _if(recoveryPhase):
                    # Stop in the entry state for one full observable cycle, then
                    # leave recovery.  A sample may be published on the leaving
                    # edge, and it is guaranteed to carry the entry group number.
                    state <<= const(ENTRY_STATE, SCAN_STATE_WIDTH)
                    faultActive <<= 0
                    with _if(enable):
                        sampleValid <<= 1
                        sampleGroup <<= const(ENTRY_GROUP, SCAN_GROUP_WIDTH)
                        sampleEpoch <<= epoch
                        fsm <<= const(FSM_REQUEST, FSM_WIDTH)
                    with _else():
                        fsm <<= const(FSM_RUN, FSM_WIDTH)
                with _else():
                    state <<= const(ENTRY_STATE, SCAN_STATE_WIDTH)
                    recoveryPhase <<= 1
                    recovered <<= 1
                    faultActive <<= 0

            with _elseif(fsmRun):
                with _if(enable):
                    sampleValid <<= 1
                    sampleGroup <<= currentGroup
                    sampleEpoch <<= epoch
                    fsm <<= const(FSM_REQUEST, FSM_WIDTH)

            with _elseif(fsmRequest):
                with _if(sampleReady):
                    with _if(responseMatchesPending):
                        # Zero-latency response: complete this sample and publish
                        # the next group without adding a turnaround cycle.
                        sampleValid <<= 0
                        recordValid <<= 1
                        recordGroup <<= sampleGroup
                        recordEpoch <<= sampleEpoch
                        recordStatus <<= 0
                        state <<= nextState
                        with _if(enable):
                            sampleValid <<= 1
                            sampleGroup <<= nextGroup
                            sampleEpoch <<= epoch
                            fsm <<= const(FSM_REQUEST, FSM_WIDTH)
                        with _else():
                            fsm <<= const(FSM_RUN, FSM_WIDTH)
                    with _else():
                        sampleValid <<= 0
                        waitingGroup <<= sampleGroup
                        waitingEpoch <<= sampleEpoch
                        fsm <<= const(FSM_RESPONSE, FSM_WIDTH)

            with _elseif(fsmResponse):
                with _if(responseMatchesWaiting):
                    recordValid <<= 1
                    recordGroup <<= waitingGroup
                    recordEpoch <<= waitingEpoch
                    recordStatus <<= 0
                    state <<= nextState
                    with _if(enable):
                        sampleValid <<= 1
                        sampleGroup <<= nextGroup
                        sampleEpoch <<= epoch
                        fsm <<= const(FSM_REQUEST, FSM_WIDTH)
                    with _else():
                        fsm <<= const(FSM_RUN, FSM_WIDTH)


def ScannerModule():
    """Alias retained for callers using the shorter module name."""
    ThreeStateScannerModule()


def ThreeStateScanner():
    """Alias for callers using the design's descriptive name."""
    ThreeStateScannerModule()


__all__ = [
    "ENTRY_GROUP",
    "ENTRY_STATE",
    "EPOCH_WIDTH",
    "FSM_RECOVER",
    "FSM_REQUEST",
    "FSM_RESPONSE",
    "FSM_RUN",
    "SCAN_GROUP_WIDTH",
    "SCAN_STATE_WIDTH",
    "ScannerModule",
    "ThreeStateScanner",
    "ThreeStateScannerModule",
]
