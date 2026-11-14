// Sucht in allen Datenbloecken nach Folgen von Zeigern auf Funktionen (Vtables) und gibt sie aus.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.mem.*;
import ghidra.program.model.listing.*;
import java.io.*;

public class DumpVtables extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        PrintWriter w = new PrintWriter(new FileWriter(args[0]));
        Memory mem = currentProgram.getMemory();
        FunctionManager fm = currentProgram.getFunctionManager();
        for (MemoryBlock b : mem.getBlocks()) {
            if (b.isExecute() || !b.isInitialized()) continue;
            Address a = b.getStart();
            Address end = b.getEnd();
            while (a.add(4).compareTo(end) < 0) {
                int run = 0;
                Address s = a;
                while (a.add(4).compareTo(end) < 0) {
                    long v = mem.getInt(a) & 0xffffffffL;
                    Address t = currentProgram.getAddressFactory().getDefaultAddressSpace().getAddress(v);
                    Function f = fm.getFunctionAt(t);
                    if (f == null) break;
                    run++; a = a.add(4);
                }
                if (run >= 6) {
                    w.println("VTABLE @ " + s + " (" + run + " Eintraege)");
                    for (int i = 0; i < run; i++) {
                        long v = mem.getInt(s.add(4 * i)) & 0xffffffffL;
                        Address t = currentProgram.getAddressFactory().getDefaultAddressSpace().getAddress(v);
                        Function f = fm.getFunctionAt(t);
                        w.println(String.format("  +0x%02x -> %s @ %s", 4 * i, f.getName(), t));
                    }
                }
                if (a.equals(s)) a = a.add(4);
            }
        }
        w.close();
    }
}
