#!/bin/csh -f
# Run from csh/tcsh; no Bash syntax and no caller-owned REV5_RUN/REV5_LOG.
set rev5_action = "start"
if ($#argv > 1) then
    echo "Usage: csh -f scripts/launch_vcs.csh [start|timing|status|help]"
    exit 2
endif
if ($#argv == 1) then
    set rev5_action = "$argv[1]"
endif
if ("$rev5_action" == "help") then
    echo "Usage: csh -f scripts/launch_vcs.csh [start|timing|status]"
    echo "start: snapshot local Git HEAD under Products and start full frozen-vector VCS replay"
    echo "timing: capture port/ACT/Tile latency CSV and analyze measured contracts"
    echo "status: report the last launch using files, independent of shell job tables"
    echo "Optional environment: PRODUCTS_DIR, LOGS_DIR, REV5_PYTHON, REV5_CSH, VCS"
    exit 0
endif
if ("$rev5_action" != "start" && "$rev5_action" != "timing" && "$rev5_action" != "status") then
    echo "ERROR: unknown action $rev5_action"
    exit 2
endif

set rev5_products = "/staff/ee/eezhyzhao/Desktop/Products"
if ($?PRODUCTS_DIR) then
    set rev5_products = "$PRODUCTS_DIR"
endif
if ("$rev5_products" == "") then
    echo "ERROR: PRODUCTS_DIR is empty"
    exit 2
endif

if ("$rev5_action" == "status") then
    if (! -f "$rev5_products/rev5-latest-log.txt") then
        echo "NO_RUN: no launch record under $rev5_products"
        exit 0
    endif
    cd "$rev5_products"
    if ($status != 0) exit 2
    set rev5_log = "`cat rev5-latest-log.txt`"
    echo "LOG: $rev5_log/launcher.log"
    if (-f "$rev5_log/state.txt") then
        set rev5_state = `cat "$rev5_log/state.txt"`
        echo "STATE: $rev5_state"
    endif
    if (-f "$rev5_log/exit_code.txt") then
        set rev5_rc = `cat "$rev5_log/exit_code.txt"`
        echo "EXIT_CODE: $rev5_rc"
        if ("$rev5_rc" == "0") then
            echo "FINISHED: check this run's manifest and required suite PASS logs."
            exit 0
        endif
        if (-f "$rev5_log/launcher.log") tail -n 30 "$rev5_log/launcher.log"
        exit 1
    endif
    if (-f "$rev5_log/launcher.pid") then
        set rev5_pid = `cat "$rev5_log/launcher.pid"`
        kill -0 "$rev5_pid" >& /dev/null
        if ($status == 0) then
            echo "RUNNING: worker PID $rev5_pid; no completion recorded yet."
            if (-f "$rev5_log/launcher.log") tail -n 12 "$rev5_log/launcher.log"
            exit 0
        endif
    endif
    echo "INCOMPLETE: no live worker/completion record; inspect the log above."
    exit 1
endif

echo "[Rev5] Checking Python, VCS and launch tools..."
set rev5_python = "python3"
if ($?REV5_PYTHON) then
    set rev5_python = "$REV5_PYTHON"
endif
set rev5_csh = "/bin/csh"
if ($?REV5_CSH) then
    set rev5_csh = "$REV5_CSH"
endif
set rev5_vcs = "vcs"
if ($?VCS) then
    set rev5_vcs = "$VCS"
endif
foreach rev5_tool ("$rev5_python" "$rev5_csh" "$rev5_vcs" git tar flock nohup)
    which "$rev5_tool" >& /dev/null
    if ($status != 0) then
        echo "ERROR: executable not found: $rev5_tool"
        echo "Load your existing VCS environment in csh before launching."
        echo "For an installed VCS outside PATH: setenv VCS /absolute/path/to/vcs"
        echo "No simulation was started."
        exit 2
    endif
end
"$rev5_python" -c 'import sys; assert sys.version_info >= (3,6), "Python >=3.6 required"; print("Python: " + sys.version.split()[0])'
if ($status != 0) exit 2

cd "$0:h/.."
if ($status != 0) exit 2
cd "../.."
if ($status != 0) exit 2
set rev5_repo = "$cwd"
if (! -d "$rev5_repo/.git" && ! -f "$rev5_repo/.git") then
    echo "ERROR: start from the Tile_eval Git checkout, not an exported run snapshot."
    exit 2
endif

mkdir -p "$rev5_products"
if ($status != 0) then
    echo "ERROR: cannot create Products directory: $rev5_products"
    exit 2
endif
cd "$rev5_products"
if ($status != 0) exit 2
set rev5_products = "$cwd"
set rev5_logs = "$rev5_products/logs"
if ($?LOGS_DIR) then
    set rev5_logs = "$LOGS_DIR"
endif
if ("$rev5_logs" == "") then
    echo "ERROR: LOGS_DIR is empty"
    exit 2
endif
mkdir -p "$rev5_logs"
if ($status != 0) exit 2
cd "$rev5_logs"
if ($status != 0) exit 2
set rev5_logs = "$cwd"

# A nonblocking lock also remains held around the actual runner in the worker.
flock -n -E 75 "$rev5_products/.rev5-vcs.lock" true
set rev5_lock_status = $status
if ($rev5_lock_status != 0) then
    echo "ERROR: another launcher holds the Rev5 lock, or the lock is unavailable."
    echo "Use: csh -f scripts/launch_vcs.csh status"
    exit $rev5_lock_status
endif

set rev5_stamp = "`date +%Y%m%d-%H%M%S`"
set rev5_tag = "vcs-rev5-$rev5_stamp-$$"
set rev5_run = "$rev5_products/$rev5_tag"
set rev5_log = "$rev5_logs/$rev5_tag"
mkdir -p "$rev5_run/source" "$rev5_log"
if ($status != 0) exit 2
echo "$rev5_log" >! "$rev5_products/rev5-latest-log.txt"
echo "$rev5_run" >! "$rev5_products/rev5-latest-run.txt"
echo "PREPARING" >! "$rev5_log/state.txt"
echo "$rev5_action" >! "$rev5_log/run-mode.txt"
echo "RUN: $rev5_run"
echo "LOG: $rev5_log/launcher.log"

# Avoid git -C so the launcher also works with older CentOS 7 Git.
cd "$rev5_repo"
if ($status != 0) goto prepare_failed
git rev-parse HEAD >! "$rev5_log/source-commit.txt"
if ($status != 0) goto prepare_failed
set rev5_commit = `cat "$rev5_log/source-commit.txt"`
echo "SOURCE_COMMIT: $rev5_commit"
git archive --format=tar --output="$rev5_run/source.tar" "$rev5_commit"
if ($status != 0) goto prepare_failed
tar -xf "$rev5_run/source.tar" -C "$rev5_run/source"
if ($status != 0) goto prepare_failed
set rev5_root = "$rev5_run/source/Arch_UPGRADE/rev5"
if (! -f "$rev5_root/scripts/vcs_worker.csh") then
    echo "ERROR: local Git HEAD does not contain the csh worker; update the checkout first."
    goto prepare_failed
endif
cd "$rev5_root"
if ($status != 0) goto prepare_failed

echo "[Rev5] Verifying frozen sources and stimuli..."
"$rev5_python" tools/frozen_inputs.py >&! "$rev5_log/frozen-inputs.log"
if ($status != 0) then
    cat "$rev5_log/frozen-inputs.log"
    goto prepare_failed
endif
echo "PREPARED" >! "$rev5_log/state.txt"

# Pass resolved directories as arguments; do not depend on parent shell variables.
nohup "$rev5_csh" -f "$rev5_root/scripts/vcs_worker.csh" "$rev5_run" "$rev5_log" "$rev5_products/.rev5-vcs.lock" "$rev5_python" "$rev5_action" < /dev/null >&! "$rev5_log/launcher.log" &
set rev5_pid = $!
echo "$rev5_pid" >! "$rev5_log/launcher.pid"
echo "WORKER_PID: $rev5_pid"
printf 'tail -f "%s/launcher.log"\n' "$rev5_log"
sleep 1
if (-f "$rev5_log/exit_code.txt") then
    set rev5_rc = `cat "$rev5_log/exit_code.txt"`
    echo "Worker already exited: $rev5_rc"
    tail -n 30 "$rev5_log/launcher.log"
    exit $rev5_rc
endif
kill -0 "$rev5_pid" >& /dev/null
if ($status != 0) then
    echo "ERROR: worker exited without a completion record."
    tail -n 30 "$rev5_log/launcher.log"
    exit 2
endif
echo "STARTED: background worker is alive; this is not a simulation PASS."
exit 0

prepare_failed:
echo "PREPARATION_FAILED" >! "$rev5_log/state.txt"
echo "2" >! "$rev5_log/exit_code.txt"
echo "ERROR: preparation failed; no VCS job started. Inspect $rev5_log"
exit 2
