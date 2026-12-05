package org.usvm.machine

import io.ksmt.solver.*
import io.ksmt.expr.KExpr
import io.ksmt.sort.KBoolSort
import kotlin.time.Duration

class Meter<T: KSolverConfiguration>(private val label: String, private val inner: KSolver<T>): KSolver<T> by inner {
    private val counts = mutableMapOf<String,Int>()
    private var nanos = 0L
    init {
        Runtime.getRuntime().addShutdownHook(Thread {
            println("METER " + label + " " + nanos + " " + counts.toSortedMap().entries.joinToString(",") { it.key + "=" + it.value })
        })
    }
    private inline fun measure(timeout: Duration, block: () -> KSolverStatus): KSolverStatus {
        val start = System.nanoTime()
        val status = block()
        nanos += System.nanoTime() - start
        val key = status.toString() + "_" + timeout.inWholeMilliseconds
        counts[key] = (counts[key] ?: 0) + 1
        return status
    }
    override fun check(timeout: Duration) = measure(timeout) { inner.check(timeout) }
    override fun checkWithAssumptions(assumptions: List<KExpr<KBoolSort>>, timeout: Duration) =
        measure(timeout) { inner.checkWithAssumptions(assumptions, timeout) }
}
