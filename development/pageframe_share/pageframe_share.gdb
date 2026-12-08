set pagination off
set confirm off
set detach-on-fork off
set follow-fork-mode parent
set schedule-multiple on
set logging file gdb-pageframe.log
set logging overwrite on
set logging enabled on

python
import gdb
import time

def timestamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())

def on_stop(event):
    if isinstance(event, gdb.SignalEvent):
        print("GDB_STOP signal=%s time=%s" % (event.stop_signal, timestamp()))

def on_cont(event):
    print("GDB_CONT time=%s" % timestamp())

gdb.events.stop.connect(on_stop)
gdb.events.cont.connect(on_cont)
end

handle SIGSTOP stop print pass

break checkpoint
commands
    silent
    printf "GDB_CHECKPOINT name=%s pid=%d\n", name, pid
    continue
end

run
