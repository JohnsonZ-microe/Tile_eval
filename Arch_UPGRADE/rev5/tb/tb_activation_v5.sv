`timescale 1ns/1ps
module tb_activation_v5;
    logic clk=0,rst_n=0;
    always #5 clk=~clk;
    logic dv=0,dov,av=0,aov,tv=0;
    logic [31:0] da,db,dr,g[0:3],u[0:3],w[0:3],cfg[0:7];
    logic [15:0] gb=0,ub=0,h[0:3],tc;
    logic [31:0] tr,te;
    pe5_fdiv divider(.clk,.rst_n,.in_valid(dv),.a(da),.b(db),.out_valid(dov),.result(dr));
    pe5_act act(.clk,.rst_n,.in_valid(av),.g,.u,.w,.gb,.ub,.cfg,.out_valid(aov),.h);
    pe5_tanh_rom tanh_rom(.clk,.code(tc),.value(tr));
    bit de[0:127],ae[0:127];
    logic [31:0] dex[0:127];
    logic [15:0] aex[0:127][0:3];
    int cycle=0,checked_d=0,checked_a=0,checked_t=0,cancelled=0,fd,rc,latency;
    logic [31:0] temp,egb,eub;
    string dir,op;
    task automatic tick;
        @(posedge clk);#1;cycle++;
        if (rst_n) begin
            if (dov!==de[cycle%128]||aov!==ae[cycle%128]) $fatal(1,"valid/latency cycle=%0d div=%b/%b act=%b/%b",cycle,dov,de[cycle%128],aov,ae[cycle%128]);
            if (dov) begin
                if(dr!==dex[cycle%128])$fatal(1,"division cycle=%0d got=%h expected=%h",cycle,dr,dex[cycle%128]);
                checked_d++;
            end
            if (aov) begin
                for(int l=0;l<4;l++)if(h[l]!==aex[cycle%128][l])$fatal(1,"ACT cycle=%0d lane=%0d got=%h expected=%h",cycle,l,h[l],aex[cycle%128][l]);
                checked_a++;
            end
            if(tv)begin if(tr!==te)$fatal(1,"tanh code=%h got=%h expected=%h",tc,tr,te);checked_t++;end
        end else if(dov!==0||aov!==0)$fatal(1,"reset valid");
        de[cycle%128]=0;ae[cycle%128]=0;
        @(negedge clk);
    endtask
    function automatic bit pending;
        pending=0;for(int k=0;k<128;k++)pending|=de[k]|ae[k];
    endfunction
    task automatic drain;
        dv=0;av=0;tv=0;
        while(pending())tick();
        tick();
    endtask
    task automatic reset_all;
        dv=0;av=0;tv=0;rst_n=0;
        for(int k=0;k<128;k++)begin cancelled+=int'(de[k])+int'(ae[k]);de[k]=0;ae[k]=0;end
        repeat(3)tick();rst_n=1;
    endtask
    initial begin
        if(!$value$plusargs("ACT_VECTORS=%s",dir))$fatal(1,"missing ACT_VECTORS");
        for(int k=0;k<128;k++)begin de[k]=0;ae[k]=0;end
        for(int k=0;k<8;k++)cfg[k]=pe4_pkg::V41_ACT[k];
        reset_all();
        fd=$fopen({dir,"/div.txt"},"r");if(!fd)$fatal(1,"div vectors");
        while(!$feof(fd))begin
            rc=$fscanf(fd,"%h %h %h",da,db,temp);
            if(rc==3)begin
                if(cycle%97==0)begin dv=0;tick();end
                dv=1;de[(cycle+29)%128]=1;dex[(cycle+29)%128]=temp;tick();
            end else if(!$feof(fd))$fatal(1,"malformed div vectors");
        end
        $fclose(fd);drain();
        // Reset with a full divider pipeline, then verify an empty drain.
        repeat(12)begin dv=1;da=32'h3f800000;db=32'h41c80000;de[(cycle+29)%128]=1;dex[(cycle+29)%128]=32'h3d23d70a;tick();end
        reset_all();drain();
        fd=$fopen({dir,"/tanh.txt"},"r");if(!fd)$fatal(1,"tanh vectors");
        while(!$feof(fd))begin
            rc=$fscanf(fd,"%h %h",tc,te);
            if(rc==2)begin tv=1;tick();end else if(!$feof(fd))$fatal(1,"malformed tanh vectors");
        end
        $fclose(fd);drain();
        fd=$fopen({dir,"/act.txt"},"r");if(!fd)$fatal(1,"ACT vectors");
        while(!$feof(fd))begin
            rc=$fscanf(fd,"%s",op);
            if(rc==1)begin
                case(op)
                    "C":begin
                        drain();latency=24;
                        for(int k=0;k<8;k++)begin rc=$fscanf(fd,"%h",cfg[k]);if(rc!=1)$fatal(1,"cfg parse");if(cfg[k]!=pe4_pkg::V41_ACT[k])latency=64;end
                    end
                    "A":begin
                        rc=$fscanf(fd,"%h %h",egb,eub);if(rc!=2)$fatal(1,"bias parse");gb=egb[15:0];ub=eub[15:0];
                        for(int l=0;l<4;l++)begin
                            rc=$fscanf(fd,"%h %h %h %h",g[l],u[l],w[l],temp);if(rc!=4)$fatal(1,"ACT parse");aex[(cycle+latency)%128][l]=temp[15:0];
                        end
                        av=1;ae[(cycle+latency)%128]=1;tick();
                    end
                    "B":begin av=0;tick();end
                    "R":begin reset_all();end
                    "F":begin drain();end
                    default:$fatal(1,"unknown op %s",op);
                endcase
            end
        end
        $fclose(fd);drain();
        if(checked_d!=151374||checked_t!=65536||checked_a<3800||cancelled==0)$fatal(1,"coverage d=%0d t=%0d a=%0d cancelled=%0d",checked_d,checked_t,checked_a,cancelled);
        $display("REV5_ACTIVATION_PASS div=%0d tanh=%0d act=%0d cancelled=%0d",checked_d,checked_t,checked_a,cancelled);$finish;
    end
    initial begin #5000000;$fatal(1,"activation watchdog");end
endmodule
