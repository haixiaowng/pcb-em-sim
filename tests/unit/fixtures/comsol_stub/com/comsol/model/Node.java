package com.comsol.model;

/**
 * Compile-only stub of the COMSOL Java API surface that export-reference generates (NOT the COMSOL API):
 * lets the unit tests type-check the generated .java files with javac. Every node is chainable.
 */
public class Node {
    public Node component() { return this; }
    public Node component(String t) { return this; }
    public Node geom() { return this; }
    public Node geom(String t) { return this; }
    public Node geom(String t, int dim) { return this; }
    public Node create(String t, String kind) { return this; }
    public Node create(String t, String kind, int dim) { return this; }
    public Node create(String t, String kind, String geom) { return this; }
    public Node create(String t, int dim) { return this; }
    public Node create(String t, boolean b) { return this; }
    public Node create(String t) { return this; }
    public Node feature(String t) { return this; }
    public Node selection() { return this; }
    public Node selection(String t) { return this; }
    public Node named(String t) { return this; }
    public Node all() { return this; }
    public Node label(String s) { return this; }
    public Node set(String k, String v) { return this; }
    public Node set(String k, String[] v) { return this; }
    public Node set(String k, double v) { return this; }
    public Node set(String k, double[] v) { return this; }
    public Node set(String k, int v) { return this; }
    public Node set(String k, int[] v) { return this; }
    public Node set(String k, boolean v) { return this; }
    public Node set(String k, String v, String descr) { return this; }
    public Node set(String... names) { return this; }
    public Node param() { return this; }
    public Node study() { return this; }
    public Node study(String t) { return this; }
    public Node result() { return this; }
    public Node numerical() { return this; }
    public Node numerical(String t) { return this; }
    public Node dataset() { return this; }
    public Node dataset(String t) { return this; }
    public Node export() { return this; }
    public Node export(String t) { return this; }
    public Node material() { return this; }
    public Node material(String t) { return this; }
    public Node propertyGroup(String t) { return this; }
    public Node physics() { return this; }
    public Node physics(String t) { return this; }
    public Node cpl() { return this; }
    public Node cpl(String t) { return this; }
    public Node mesh() { return this; }
    public Node mesh(String t) { return this; }
    public Node lengthUnit(String u) { return this; }
    public void run() { }
    public String[] tags() { return new String[0]; }
    public double[][] getReal() { return new double[][]{{0.0}}; }
    public int getNumElem() { return 0; }
}
