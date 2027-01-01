package com.telua.aaos.audio;

/**
 * Sample AIDL-style callback interface for testing Visual Code & Code Graph.
 */
public interface ICarVolumeCallback {
    void onGroupVolumeChanged(int zoneId, int groupId, int flags);

    void onMasterMuteChanged(int zoneId, boolean muted);

    abstract class Stub implements ICarVolumeCallback {
        protected final String mDescriptor = "com.telua.aaos.audio.ICarVolumeCallback";

        public String getInterfaceDescriptor() {
            return mDescriptor;
        }
    }
}

interface AudioZoneListener {
    void onZoneConfigUpdated(int zoneId, int maxGainDb);
}
