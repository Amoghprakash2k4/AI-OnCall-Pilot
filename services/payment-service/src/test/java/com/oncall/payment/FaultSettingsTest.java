package com.oncall.payment;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

class FaultSettingsTest {

    @Test
    void failureRateZeroNeverFailsAndOneAlwaysFails() {
        assertFalse(new FaultSettings(0, 0.0).shouldFail());
        assertTrue(new FaultSettings(0, 1.0).shouldFail());
    }

    @Test
    void updateChangesValues() {
        FaultSettings faults = new FaultSettings(50, 0.0);
        faults.update(3000, 0.3);
        assertEquals(3000, faults.delayMs());
        assertEquals(0.3, faults.failureRate());
    }

    @Test
    void rejectsInvalidValues() {
        assertThrows(IllegalArgumentException.class, () -> new FaultSettings(-1, 0));
        assertThrows(IllegalArgumentException.class, () -> new FaultSettings(0, 1.5));
        FaultSettings faults = new FaultSettings(50, 0.0);
        assertThrows(IllegalArgumentException.class, () -> faults.update(50, -0.1));
        assertEquals(0.0, faults.failureRate()); // unchanged after a rejected update
    }
}
