package com.telua.samples;

import java.util.List;
import java.util.Map;

/**
 * Code Graph false-caller verification sample:
 *  - Two unrelated interfaces share the same method name: `onChange()`
 *  - `Screen.onKey()` calls `mListener.onChange()` BEFORE `private @Nullable PowerListener mListener;`
 *  - `VolumePanel.adjust()` is in the SAME file and ALSO uses a field named `mListener` (VolumeListener)
 *  - Includes `Outer.Inner` and nested generic `Map<String, List<PowerListener>>` field types
 *
 * Expected Code Graph result:
 *  - Callers of `VolumeListener.onChange` -> ONLY `VolumePanel.adjust` (NOT `Screen.onKey`)
 *  - Callers of `PowerListener.onChange`  -> ONLY `Screen.onKey` (NOT `VolumePanel.adjust`)
 */
interface VolumeListener {
    void onChange();
}

interface PowerListener {
    void onChange();
}

class Screen {
    void onKey() {
        mListener.onChange();
    }

    // Annotated field declared AFTER the method that calls it
    private @Nullable PowerListener mListener;
    private Map<String, List<PowerListener>> mBackups;
}

class VolumePanel {
    void adjust() {
        mListener.onChange();
    }

    // Same field name `mListener` in a sibling class within the same file
    private @Nullable VolumeListener mListener;
}
