#!/bin/csh -f
# Internal worker: all paths are explicit arguments, no Bash or caller variables.
if ($#argv != 4 && $#argv != 5) then
    echo "ERROR: worker requires RUN_DIR LOG_DIR LOCK_FILE PYTHON [start|timing]"
    exit 2
endif
set rev5_run = "$argv[1]"
set rev5_log = "$argv[2]"
set rev5_lock = "$argv[3]"
set rev5_python = "$argv[4]"
set rev5_mode = "start"
if ($#argv == 5) then
    set rev5_mode = "$argv[5]"
endif
if ("$rev5_mode" != "start" && "$rev5_mode" != "timing") exit 2
set rev5_root = "$rev5_run/source/Arch_UPGRADE/rev5"
set rev5_rc = 2
cd "$rev5_root"
if ($status != 0) goto finish
echo "RUNNING" >! "$rev5_log/state.txt"
if ("$rev5_mode" == "timing") then
    echo "[Rev5] Starting timing capture and component checks."
    flock -n -E 75 "$rev5_lock" "$rev5_python" -u scripts/run_timing.py --frozen
    set rev5_rc = $status
else
    echo "[Rev5] Starting full single-Tile VCS replay."
    flock -n -E 75 "$rev5_lock" "$rev5_python" -u scripts/run_vcs.py --suite all --step-suite full --frozen-vectors
    set rev5_rc = $status
endif
if ($rev5_rc == 75) echo "ERROR: another run owns the Rev5 lock; this runner was not started."

# Preserve per-stage logs for the existing Products/logs return flow.
set nonomatch
set rev5_copy_failed = 0
foreach rev5_result ("$rev5_root"/results/vcs-*)
    if (-d "$rev5_result") then
        if (-f "$rev5_result/manifest.json") then
            set rev5_dest = "$rev5_log/$rev5_result:t"
            mkdir -p "$rev5_dest"
            if ($status != 0) set rev5_copy_failed = 1
            foreach rev5_file ("$rev5_result"/*.log "$rev5_result"/*.json "$rev5_result"/*.csv "$rev5_result"/exit_code.txt)
                if (-f "$rev5_file") then
                    cp "$rev5_file" "$rev5_dest/"
                    if ($status != 0) set rev5_copy_failed = 1
                endif
            end
        endif
    endif
end
if ($rev5_copy_failed != 0) then
    echo "ERROR: failed to collect some stage logs; full products remain under $rev5_run"
    if ($rev5_rc == 0) set rev5_rc = 74
endif

finish:
if ($rev5_rc == 0) then
    echo "FINISHED" >! "$rev5_log/state.txt"
else
    echo "FAILED" >! "$rev5_log/state.txt"
endif
echo "$rev5_rc" >! "$rev5_log/exit_code.tmp"
mv -f "$rev5_log/exit_code.tmp" "$rev5_log/exit_code.txt"
echo "[Rev5] EXIT_CODE: $rev5_rc"
exit $rev5_rc
