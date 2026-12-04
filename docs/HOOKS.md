Resque Hooks
============

You can customize Resque or write plugins using its hook API. In many
cases you can use a hook rather than mess with Resque's internals.

For a list of available plugins see
<https://github.com/resque/resque/wiki/plugins>.


Worker Hooks
------------

If you wish to have a Proc called before the worker forks for the
first time, you can add it in the initializer like so:

``` ruby
Resque.before_first_fork do
  puts "Call me once before the worker forks the first time"
end
```

You can also run a hook before _every_ fork:

``` ruby
Resque.before_fork do |job|
  puts "Call me before the worker forks"
end
```

Both `before_first_fork` and `before_fork` hooks will be run in the **parent** process. So, be
careful - any changes you make will be permanent for the lifespan of
the worker.

And after forking:

``` ruby
Resque.after_fork do |job|
  puts "Call me after the worker forks"
end
```

The `after_fork` hook will be run in the **child** process and is passed
the current job. Any changes you make, therefore, will only live as
long as the job currently being processes.

All worker hooks can also be set using a setter, e.g.

``` ruby
Resque.after_fork = proc { puts "called" }
```

When the worker is paused (via SIGUSR2):

``` ruby
Resque.before_pause do |worker|
  puts "Call me before the worker pauses"
end
```

The `before_pause` hook will be run in the **parent** process.


When the worker resumes after a pause (via SIGCONT):

``` ruby
Resque.after_pause do |worker|
  puts "Call me after the worker resumes"
end
```

The `after_pause` hook will be run in the **parent** process.


When the worker finds no more jobs in the queue:

``` ruby
Resque.queue_empty do
  puts "Call me whenever the worker becomes idle"
end
```

The `queue_empty` hook will be run in the **parent** process.


When the worker is shutdown. If the worker is terminating
gracefully it may still complete jobs in progress.

``` ruby
Resque.shutdown do
  puts "Call me when the worker is shutdown"
end
```

The `shutdown` hook will be run in the **parent** process.


When the worker exits:

``` ruby
Resque.worker_exit do
  puts "Call me when the work is about to terminate"
end
```

The `worker_exit` hook will be run in the **parent** process.

Workers can also take advantage of running any code defined using Ruby's `at_exit` block by setting
`ENV["RUN_AT_EXIT_HOOKS"]=1`. By default, this is turned off. Be advised that setting this value might execute
code from gems which register their own `at_exit` hooks.

Job Hooks
---------

Plugins can utilize job hooks to provide additional behavior. A job
hook is a method name in the following format:

    HOOKNAME_IDENTIFIER

For example, a `before_perform` hook which adds locking may be defined
like this:

``` ruby
def before_perform_with_lock(*args)
  set_lock!
end
```

Once this hook is made available to your job (either by way of
inheritance or `extend`), it will be run before the job's `perform`
method is called. Hooks of each type are executed in alphabetical order,
so `before_perform_a` will always be executed before `before_perform_b`.
An unnamed hook (`before_perform`) will be executed first.

The available hooks are:

* `before_enqueue`: Called with the job args before a job is placed on the queue.
  If the hook returns `false`, the job will not be placed on the queue.

* `after_enqueue`: Called with the job args after a job is placed on the queue.
  Any exception raised propagates up to the code which queued the job.

* `before_dequeue`: Called with the job args before a job is removed from the queue.
  If the hook returns `false`, the job will not be removed from the queue.

* `after_dequeue`: Called with the job args after a job was removed from the queue.
  Any exception raised propagates up to the code which dequeued the job.

* `before_perform`: Called with the job args before perform. If it raises
  `Resque::Job::DontPerform`, the job is aborted. If other exceptions
  are raised, they will be propagated up the the `Resque::Failure`
  backend.

* `after_perform`: Called with the job args after it performs. Uncaught
  exceptions will propagate up to the `Resque::Failure` backend. *Note: If the job fails, `after_perform` hooks will not be run.*

* `around_perform`: Called with the job args. It is expected to yield in order
  to perform the job (but is not required to do so). It may handle exceptions
  thrown by `perform`, but any that are not caught will propagate up to the
  `Resque::Failure` backend.

* `on_failure`: Called with the exception and job args if any exception occurs
  while performing the job (or hooks), this includes Resque::DirtyExit.

* `always`: Called with the job args regardless of the success or failure of
  the job or any other hooks. Runs after `after_perform` and `on_failure` hooks.
  It also runs when `before_perform` aborts the job with
  `Resque::Job::DontPerform`, so it can be reached without the job performing.

Hooks are easily implemented with superclasses or modules. A superclass could
look something like this.

``` ruby
class LoggedJob
  def self.before_perform_log_job(*args)
    Logger.info "About to perform #{self} with #{args.inspect}"
  end
end

class MyJob < LoggedJob
  def self.perform(*args)
    ...
  end
end
```

Modules are even better because jobs can use many of them.

``` ruby
module ScaledJob
  def after_enqueue_scale_workers(*args)
    Logger.info "Scaling worker count up"
    Scaler.up! if Resque.info[:pending].to_i > 25
  end
end

module LoggedJob
  def before_perform_log_job(*args)
    Logger.info "About to perform #{self} with #{args.inspect}"
  end
end

module RetriedJob
  def on_failure_retry(e, *args)
    Logger.info "Performing #{self} caused an exception (#{e}). Retrying..."
    Resque.enqueue self, *args
  end
end

module CleanupJob
  def always_cleanup(*_args)
    cleanup!
  end
end

class MyJob
  extend LoggedJob
  extend RetriedJob
  extend ScaledJob
  extend CleanupJob
  def self.perform(*args)
    ...
  end
end
```

Execution Reports
-----------------

`Job#perform` keeps its existing contract: it returns `true` when the job
body completed, `false` when a `before_perform` hook canceled the attempt or
an `around_perform` hook returned without yielding, and raises when an error
escaped the attempt.

When callers need to know *why* an attempt ended, use
`Job#perform_with_report`. It accepts an optional reporter and returns a
`Resque::Job::ExecutionReport`; if an exception escapes, the same report is
available through `Job#execution_report`.

``` ruby
job = Resque::Job.new(:mailers, 'class' => 'SendEmail', 'args' => [42])
report = job.perform_with_report

report.performed?          # body completed
report.body_entered?       # body was actually invoked
report.decision            # :performed, :canceled, :short_circuited or :failed
report.deciding_phase      # e.g. :before_perform, :around_perform, :perform
report.decision_hook       # the specific hook, when one made the decision
report.entered_phases      # phases reached by this attempt
report.skipped_phases      # phases never reached
report.phase(:always)      # per-phase status and hook records
report.summary.to_h        # counters and classification, including
                           # perform_failure: true only when the body failed
```

`Resque::Job::ExecutionSummary.combine(reports)` (also
`ExecutionReport.summarize(reports)`) returns the same classification over
several attempts without counting a before cancel or an around short circuit
as a body failure.

An error in `after_perform` or `always` does not erase the fact that the
body ran: the report keeps `body_entered?` and `body_completed?` true while
`deciding_phase` identifies the hook which actually ended the attempt. The
`ExecutionReport#entered_path` and `#entered_hooks` collections show what
really happened; `#skipped_phases` and `#skipped_hooks` show what did not.

A reporter can be passed directly or assigned with `Job#reporter`,
`Worker#job_reporter`, or the `Resque.job_reporter` default.
`Resque::Job::Reporter` provides callbacks such as
`started`, `phase_entered`, `hook_failed`, `decision`, and `finished`. A
worker exposes the most recent report as `Worker#last_job_report` and
continues to use its normal processed/failed statistics.
