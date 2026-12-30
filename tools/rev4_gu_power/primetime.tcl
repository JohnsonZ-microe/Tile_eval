# RTL-VCD-driven, pre-CTS conditional power. Power attributes are in watts.
proc csv {values} {
    set fields {}
    foreach value $values {lappend fields "\"[string map [list \" \"\"] $value]\""}
    return [join $fields ,]
}
proc attr {object name} {
    if {[catch {get_attribute -quiet $object $name} value] || $value eq ""} {return ""}
    return $value
}
proc main {} {
    source $::env(GU_CONFIG_TCL)
    set_app_var power_enable_analysis true
    set_app_var power_analysis_mode time_based
    set_app_var search_path [concat . $search_dirs]
    set_app_var link_path [concat * $library_db]
    read_verilog $netlist
    if {![link_design tile_ffn_v4]} {error "PT link failed"}
    if {$memory_impl eq "foundry"} {
        source $foundry_checks_tcl
        pe4_check_foundry $macro_specs $report_dir false
        pe4_register_inventory $macro_specs $report_dir
    }
    read_sdc $sdc
    if {$operating_condition ne ""} {set_operating_conditions $operating_condition}
    # Default synthesis is not routed; do not pretend to have SPEF or CTS.
    if {$name_map ne ""} {source $name_map}
    set_case_analysis 1 [get_ports rst_n]
    set_case_analysis 0 [get_ports sim_load]
    redirect $report_dir/units.rpt {report_units}
    redirect $report_dir/check_timing.rpt {check_timing}
    update_timing
    redirect $report_dir/timing.rpt {report_timing -max_paths 20}
    redirect $report_dir/activity_read.rpt {
        read_vcd -rtl -strip_path tb_tile_v4/dut $activity_vcd
    }
    redirect $report_dir/activity_before.rpt {report_switching_activity}
    redirect $report_dir/check_power.rpt {check_power}
    update_power
    redirect $report_dir/activity_after.rpt {report_switching_activity}
    redirect $report_dir/power_total.rpt {report_power -verbose}
    redirect $report_dir/power_hierarchy.rpt {report_power -hierarchy -levels 5}
    redirect $report_dir/power_clocks_existing.rpt {report_power -clocks}
    # Nonoverlapping LEAF inventory. Never sum nested hierarchy totals.
    set f [open $report_dir/leaf_power.csv w]
    puts $f [csv {path ref_name library_cell internal_w switching_w leakage_w total_w}]
    foreach_in_collection cell [get_cells -hierarchical * -filter "is_hierarchical == false"] {
        set libs [get_lib_cells -quiet -of_objects $cell]
        set library_names ""
        if {[sizeof_collection $libs] > 0} {set library_names [get_object_name $libs]}
        puts $f [csv [list [get_object_name $cell] [attr $cell ref_name] \
            $library_names [attr $cell internal_power] \
            [attr $cell switching_power] [attr $cell leakage_power] [attr $cell total_power]]]
    }
    close $f
    set f [open $report_dir/design_power.csv w]
    puts $f [csv {internal_w switching_w leakage_w total_w}]
    puts $f [csv [list [attr [current_design] internal_power] \
        [attr [current_design] switching_power] [attr [current_design] leakage_power] \
        [attr [current_design] total_power]]]
    close $f
    set macro_sink_missing 0
    set clock_sink_names [get_object_name [all_registers -clock_pins]]
    if {$memory_impl eq "foundry"} {
        set mf [open $report_dir/macro_clock_coverage.csv w]
        puts $mf "path,clock_sink_enumerated"
        foreach spec $macro_specs {
            set ref [lindex [split $spec :] 0]
            foreach_in_collection cell [get_cells -hierarchical -filter "ref_name == $ref"] {
                set pin "[get_object_name $cell]/CLK"
                set covered [expr {[lsearch -exact $clock_sink_names $pin] >= 0}]
                puts $mf "$pin,$covered"
                if {!$covered} {incr macro_sink_missing}
            }
        }
        close $mf
    }
    set f [open $report_dir/clock_sinks.txt w]
    foreach_in_collection pin [all_registers -clock_pins] {puts $f [get_object_name $pin]}
    close $f
    set f [open $report_dir/clock_estimate_status.txt w]
    if {$clock_buffer_lib_cell eq "" || $clock_wire_load_model eq "" || $clock_wire_load_library eq ""} {
        puts $f "UNKNOWN: provide clock buffer and wire-load model/library."
    } elseif {![llength [info commands estimate_clock_network_power]]} {
        puts $f "UNKNOWN: this PT version does not expose estimate_clock_network_power."
    } else {
        if {[sizeof_collection [get_lib_cells -quiet $clock_buffer_lib_cell]] != 1} {
            error "Clock buffer does not resolve uniquely"
        }
        foreach fanout $clock_max_fanouts {
            # Default excludes driven registers, avoiding their internal-power
            # double counting. This report remains separate from logic totals.
            redirect $report_dir/clock_tree_fanout_${fanout}.rpt {
                estimate_clock_network_power $clock_buffer_lib_cell \
                    -max_fanout $fanout -wire_load_model $clock_wire_load_model \
                    -library $clock_wire_load_library -input_transition $clock_transition_ns \
                    -clocks [get_clocks core_clk]
            }
        }
        if {$memory_impl eq "foundry"} {
            puts $f "CONDITIONAL: virtual pre-CTS; macro sinks missing from enumeration=$macro_sink_missing; RRAM clock load unknown."
        } else {
            puts $f "CONDITIONAL: virtual pre-CTS tree; macro clock-pin loads are uncharacterized."
        }
    }
    close $f
    set f [open $done_marker w]; puts $f "PRIMETIME_COMPLETED"; close $f
}
if {[catch {main} message]} {puts stderr "GU_FATAL: $message\n$::errorInfo"; exit 1}
exit 0
