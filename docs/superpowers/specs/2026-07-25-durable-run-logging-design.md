# Durable Run Logging Design

## Problem

`DualLogger` writes to a buffered file without flushing each message. If the
Python process is terminated before normal interpreter shutdown, recent output
can remain in memory and never reach `temp/tracker/log.txt`. Logging is also
initialized after startup work, so an early failure or interruption can leave
no run record at all.

## Design

- Initialize logging at the beginning of `main()`, immediately after resolving
  the application directory and tracker path.
- Flush the logfile after every `write()` so all completed writes survive a
  forceful process termination.
- Provide an idempotent `close()` method and context-independent run-ending
  marker support.
- Wrap the pipeline entry point so a normal finish records `COMPLETED`,
  `KeyboardInterrupt` records `INTERRUPTED`, and an unhandled exception records
  `FAILED` before it is re-raised.
- Restore the original stdout/stderr streams and close the logfile in `finally`.

## Limitations

Windows End Task, power loss, or an uncatchable process kill cannot execute a
final status handler. In those cases the run header and every write completed
before termination remain durable, but there may be no ending marker.

## Testing

- Verify a subprocess can write through `DualLogger` and be forcefully
  terminated while the written line is already visible in the logfile.
- Verify closing the logger is idempotent.
- Verify the entry-point wrapper records each terminal status and re-raises
  failures and interrupts.

