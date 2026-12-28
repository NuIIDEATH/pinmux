"""Unified ASIC & FPGA behavioral simulation stubs shared across test suites."""

from __future__ import annotations

STUBS_SV = """
`timescale 1ns/1ps
module CKMUX2D2BWP30P140 (input logic I0, input logic I1, input logic S, output logic Z);
  assign Z = S ? I1 : I0;
endmodule
module PRDW1216SCDG_H (
  inout wire PAD, input logic I, output logic C, input logic OEN, input logic IE,
  input logic SMT, input logic SR, input logic [1:0] DS, input logic PE, input logic PS,
  input logic RTE, input logic POC
);
  assign PAD = (!OEN) ? I : 1'bz;
  assign C = IE ? PAD : 1'b0;
endmodule
module PDIN_1V8_H (
  inout wire PAD, output logic C, input logic IE, input logic SMT,
  input logic PE, input logic PS, input logic POC
);
  assign C = IE ? PAD : 1'b0;
endmodule
module PRDW_I2C_FS_1V8 (
  inout wire PAD, input logic I, output logic C, input logic OE, input logic IE,
  input logic OD, input logic DS, input logic PU, input logic PD, input logic POC
);
  assign PAD = (OE && (!OD || !I)) ? I : 1'bz;
  assign C = IE ? PAD : 1'b0;
endmodule
module PANA_SW_1V8 (
  inout wire PAD, input logic I, output logic C, input logic OEN, input logic IE,
  input logic DS, input logic PE, input logic PS, inout wire AIO, input logic ANA_EN, input logic POC
);
  assign PAD = (!OEN) ? I : 1'bz;
  assign C = IE ? PAD : 1'b0;
endmodule
module PANA_TAP_1V8 (
  inout wire PAD, input logic I, output logic C, input logic OEN, input logic IE,
  input logic DS, input logic PE, input logic PS, inout wire AIO, input logic POC
);
  assign PAD = (!OEN) ? I : 1'bz;
  assign C = IE ? PAD : 1'b0;
endmodule
module PANALOG_ESD_1V8 (inout wire PAD, inout wire AIO);
`ifndef VERILATOR
  tran u_esd (PAD, AIO);
`else
  assign AIO = PAD;
`endif
endmodule
module PVDD2DGZ_H (); endmodule
module PVSS2DGZ_H (); endmodule
module PVDD1DGZ_H (); endmodule
module PVSS1DGZ_H (); endmodule
module PPOC_1V8_H (output wire POC_OUT); assign POC_OUT = 1'b0; endmodule
module PCORNERG_H (); endmodule
module PFILLER_BRK (); endmodule
module IOBUF (inout wire IO, input logic I, output logic O, input logic T);
  assign IO = (!T) ? I : 1'bz;
  assign O = IO;
endmodule
module IBUF (inout wire I, output logic O);
  assign O = I;
endmodule
module BUFGMUX (input logic I0, input logic I1, input logic S, output logic O);
  assign O = S ? I1 : I0;
endmodule
"""
