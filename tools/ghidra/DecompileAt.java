// Legt bei Bedarf eine Funktion an der Adresse an und dekompiliert sie.
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import java.io.*;

public class DecompileAt extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        PrintWriter w = new PrintWriter(new FileWriter(a[0]));
        DecompInterface ifc = new DecompInterface();
        ifc.openProgram(currentProgram);
        for (int i = 1; i < a.length; i++) {
            Address ad = toAddr(a[i]);
            Function f = getFunctionAt(ad);
            if (f == null) { disassemble(ad); f = createFunction(ad, null); }
            w.println("// ==== " + (f == null ? "?" : f.getName()) + " @ " + ad + " ====");
            if (f != null) {
                DecompileResults r = ifc.decompileFunction(f, 90, monitor);
                w.println(r.decompileCompleted() ? r.getDecompiledFunction().getC() : "// fehlgeschlagen");
            }
        }
        w.close();
    }
}
