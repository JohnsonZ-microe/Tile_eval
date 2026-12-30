# Standalone synthesis harness; never sources or edits frozen run_dc.tcl.
proc main {} {
    source $::env(GU_CONFIG_TCL)
    set_host_options -max_cores 4
    set_app_var target_library $logic_library_db
    set_app_var link_library [concat * $library_db]
    set_app_var search_path [concat . $search_dirs]
    # Preserve register names as far as DC allows; RTL activity is conditional.
    if {[llength [info commands saif_map]]} {saif_map -start}
    if {$memory_impl eq "foundry"} {
        analyze -format sverilog -define PE4_RRAM_BLACKBOX $rtl_sources
    } else {
        analyze -format sverilog -define PE4_MEM_BLACKBOX $rtl_sources
    }
    elaborate tile_ffn_v4 -parameters {RRAM_WORDS=262144}
    current_design tile_ffn_v4
    if {![link]} {error "DC link failed"}
    if {$memory_impl eq "foundry"} {
        source $foundry_checks_tcl
        pe4_check_foundry $macro_specs $report_dir true
    }
    if {$operating_condition ne ""} {set_operating_conditions $operating_condition}
    source $constraints_tcl
    set_fix_hold [get_clocks core_clk]
    redirect $report_dir/check_design.rpt {check_design}
    compile_ultra -no_autoungroup
    change_names -rules verilog -hierarchy
    if {$memory_impl eq "foundry"} {
        pe4_check_foundry $macro_specs $report_dir false
        pe4_register_inventory $macro_specs $report_dir
    }
    write -format verilog -hierarchy -output $netlist
    write_sdc $sdc
    # DC's SAIF map can be used by PX for RTL-to-gate name correspondence.
    if {[llength [info commands saif_map]]} {
        saif_map -type ptpx -write_map $generated_name_map
    }
    redirect $report_dir/area.rpt {report_area -hierarchy}
    redirect $report_dir/timing.rpt {report_timing -max_paths 20}
    redirect $report_dir/units.rpt {report_units}
    set f [open $report_dir/library_inventory.rpt w]
    foreach_in_collection lib [get_libs *] {puts $f [get_object_name $lib]}
    close $f
    set f [open $done_marker w]; puts $f "SYNTHESIS_COMPLETED"; close $f
}
if {[catch {main} message]} {puts stderr "GU_FATAL: $message\n$::errorInfo"; exit 1}
exit 0
