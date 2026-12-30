# Explicit memory instances must resolve to exactly one cell at one PVT.
proc pe4_check_foundry {specs report_dir preserve} {
    set f [open $report_dir/foundry_cells.csv w]
    puts $f "cell,expected,actual,library_cell"
    foreach spec $specs {
        lassign [split $spec :] ref expected
        set libs [get_lib_cells -quiet */$ref]
        if {[sizeof_collection $libs] != 1} {error "Foundry cell must resolve uniquely: $ref"}
        set cells [get_cells -hierarchical -quiet -filter "ref_name == $ref"]
        set actual [sizeof_collection $cells]
        puts $f "$ref,$expected,$actual,[get_object_name $libs]"
        if {$actual != $expected} {error "Foundry instance count mismatch: $ref expected=$expected actual=$actual"}
        if {$preserve} {set_dont_touch $cells true}
        foreach_in_collection cell $cells {
            set name [get_object_name $cell]
            if {[sizeof_collection [get_pins -quiet $name/CLK]] != 1} {error "Macro CLK missing: $name"}
        }
    }
    close $f
    set bad [get_cells -hierarchical -quiet -filter {ref_name =~ pe4_bb_* && ref_name !~ pe4_bb_rram*}]
    if {[sizeof_collection $bad] != 0} {error "Unexpected unbound SRAM/ROM macro"}
}
proc pe4_register_inventory {specs report_dir} {
    set macros {}
    foreach spec $specs {lappend macros [lindex [split $spec :] 0]}
    set f [open $report_dir/standard_sequential_cells.csv w]
    puts $f "path,reference,library_cell,area_library_units"
    set count 0
    foreach_in_collection cell [get_cells -hierarchical * -filter {is_hierarchical == false}] {
        set ref [get_attribute $cell ref_name]
        if {[lsearch -exact $macros $ref] >= 0 || [string match pe4_bb_* $ref]} {continue}
        set libs [get_lib_cells -quiet -of_objects $cell]
        if {[sizeof_collection $libs] != 1} {continue}
        if {[catch {get_attribute $libs is_sequential} seq] || !$seq} {continue}
        set area ""
        catch {set area [get_attribute $libs area]}
        puts $f "\"[get_object_name $cell]\",\"$ref\",\"[get_object_name $libs]\",\"$area\""
        incr count
    }
    close $f
    set f [open $report_dir/standard_sequential_count.txt w]
    puts $f "standard_sequential_cells=$count"
    puts $f "Cell count, not a claim about flip-flop bit count; inspect MBFF/latch cell definitions."
    close $f
}
