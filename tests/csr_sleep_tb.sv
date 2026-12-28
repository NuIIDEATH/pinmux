// Board demo, MAIN_NS GPIO1_2. Explicitly model UPF clamps upstream of AON.
`timescale 1ns/1ps
module csr_sleep_tb;
  import pinmux_csr_main_ns_pkg::*;
  logic clk = 0, rst_n = 0, por_n = 0;
  logic psel = 0, penable = 0, hold = 0, save = 0, iso = 0;
  logic [31:0] wdata = 0;
  wire ready, error;
  pinmux_csr_main_ns__in_t hw_in;
  pinmux_csr_main_ns__out_t hw_out;
  assign hw_in.arst_n = rst_n;
  always #5 clk = ~clk;

  pinmux_csr_main_ns csr(
    .clk, .rst(!rst_n), .hwif_in(hw_in), .hwif_out(hw_out),
    .s_apb_psel(psel), .s_apb_penable(penable), .s_apb_pwrite(1'b1),
    .s_apb_pprot('0), .s_apb_paddr(9'h008), .s_apb_pwdata(wdata),
    .s_apb_pstrb(4'b0100), .s_apb_pready(ready), .s_apb_pslverr(error)
  );

  wire [2:0] sleep_mode;
  wire core_o, core_oe, core_ana;
  pinmux_core_main core(
    .cfg_pad_gpio1_2_sleep_mode(hw_out.pad_gpio1_2.sleep_mode.value),
    .cfg_pad_gpio1_2_func_sel(hw_out.pad_gpio1_2.func_sel.value),
    .cfg_pad_gpio1_2_oe_ovr_en(hw_out.pad_gpio1_2.oe_ovr_en.value),
    .cfg_pad_gpio1_2_oe_ovr_val(hw_out.pad_gpio1_2.oe_ovr_val.value),
    .pin_gpio0_2_o(1'b0), .pin_gpio0_2_oe(1'b1),
    .pad_gpio1_2_core_oe(core_oe), .pad_gpio1_2_core_o(core_o),
    .pad_gpio1_2_core_ana_en(core_ana), .pad_gpio1_2_core_sleep_mode(sleep_mode)
  );
  wire dft_o, dft_oe, dft_hold;
  dft_pad_bypass_main dft(
    .dft_iddq_mode(1'b0), .dft_scan_mode(1'b0), .dft_atb_mode(1'b0),
    .main_pad_hold(hold), .pad_gpio1_2_core_sleep_mode(sleep_mode),
    .pad_gpio1_2_core_ana_en(core_ana), .pad_gpio1_2_core_o(core_o),
    .pad_gpio1_2_core_oe(core_oe), .pad_gpio1_2_pad_o(dft_o),
    .pad_gpio1_2_pad_oe(dft_oe), .pad_gpio1_2_pad_hold_en(dft_hold)
  );
  wire held_o, held_oe, held_rte;
  wire [1:0] held_pull;
  pinmux_ret_aon aon(
    .clk, .rst_n(por_n), .pmu_save_main(save),
    .pad_gpio1_2_in_o(iso ? 1'b0 : dft_o), .pad_gpio1_2_in_oe(iso ? 1'b0 : dft_oe),
    .pad_gpio1_2_in_pull(2'b00),
    .pad_gpio1_2_in_hold_en(iso ? 1'b1 : dft_hold),
    .pad_gpio1_2_out_oe(held_oe), .pad_gpio1_2_out_o(held_o), .pad_gpio1_2_out_hold_en(held_rte),
    .pad_gpio1_2_out_pull(held_pull)
  );
  padring_asic ring(
    .pad_gpio1_2_pad_oe(held_oe), .pad_gpio1_2_pad_o(held_o),
    .pad_gpio1_2_pad_virt_od_en(1'b0), .pad_gpio1_2_pad_hold_en(held_rte),
    .pad_gpio1_2_pad_pull(held_pull)
  );

  task automatic check_pad(input logic [2:0] mode);
    if (ring.u_pad_gpio1_2.OEN !== (mode == 3)) $fatal(1, "OEN, mode=%d", mode);
    if (ring.u_pad_gpio1_2.RTE !== (mode == 4)) $fatal(1, "RTE, mode=%d", mode);
    if ((mode == 1 || mode == 2) && ring.u_pad_gpio1_2.I !== (mode == 2))
      $fatal(1, "Data, mode=%d", mode);
  endtask

  initial begin
    #10000 $fatal(1, "APB timeout");
  end
  initial begin
    repeat (3) @(negedge clk);
    if (held_pull !== 2'd2 || ring.u_pad_gpio1_2.OEN !== 1'b1)
      $fatal(1, "POR reset electrical state fail: pull=%0d OEN=%b", held_pull, ring.u_pad_gpio1_2.OEN);
    por_n = 1;
    for (int i = 1; i <= 4; i++) begin
      rst_n = 1;
      @(negedge clk);
      if (sleep_mode !== 1) $fatal(1, "Bad reset");
      psel = 1;
      wdata = i << 16;
      @(negedge clk);
      penable = 1;
      do @(posedge clk); while (!ready);
      if (error) $fatal(1, "APB error");
      @(negedge clk);
      psel = 0;
      penable = 0;
      if (sleep_mode !== i[2:0]) $fatal(1, "APB did not program mode %d", i);
      hold = 1; #2; check_pad(i[2:0]);
      save = 1; #2; iso = 1; #2; check_pad(i[2:0]);
      rst_n = 0; #12; check_pad(i[2:0]);
      rst_n = 1; #10; iso = 0; #2; save = 0; #2; hold = 0; #2;
      if (held_oe !== 1 || held_rte !== 0) $fatal(1, "Wake failed");
      rst_n = 0; #12;
    end
    $display("CSR_SLEEP_PASS");
    $finish;
  end
endmodule
