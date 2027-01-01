package com.telua.aaos.audio;

import java.util.HashMap;
import java.util.Map;

/**
 * Sample AAOS volume service with fields, AIDL Stub inheritance, overloads,
 * and multi-line chained calls for testing Visual Code tab.
 */
public class CarVolumeService extends ICarVolumeCallback.Stub implements AudioZoneListener {
    public static final int DEFAULT_ZONE_ID = 0;
    public static final int MAX_GAIN_DB = 100;

    private final Object mLock = new Object();
    private final VehiclePolicyEngine mPolicyEngine;
    private final Map<Integer, Integer> mZoneGains = new HashMap<>();

    private int mNumber = 4;
    private int mCurrentGainDb = 50;
    private boolean mMuted = false;

    public CarVolumeService(VehiclePolicyEngine policyEngine) {
        this.mPolicyEngine = policyEngine;
    }

    public int setGroupVolume(int groupId, int index) {
        return setGroupVolume(DEFAULT_ZONE_ID, groupId, index, 0);
    }

    public int setGroupVolume(int zoneId, int groupId, int index, int flags) {
        synchronized (mLock) {
            int clamped = mPolicyEngine.evaluateGain(zoneId, index);
            VehiclePolicyEngine.GainRequest req = mPolicyEngine.newBuilder()
                    .setZoneId(zoneId)
                    .setGroupId(groupId)
                    .setTargetGain(clamped)
                    .build();

            mCurrentGainDb = mPolicyEngine.applyRequest(req);
            mZoneGains.put(zoneId, mCurrentGainDb);
            onGroupVolumeChanged(zoneId, groupId, flags);
            return mCurrentGainDb;
        }
    }

    public void setMasterMute(int zoneId, boolean muted) {
        synchronized (mLock) {
            mMuted = muted;
            onMasterMuteChanged(zoneId, muted);
        }
    }

    public int getCurrentGainDb() {
        return mCurrentGainDb;
    }

    public int getGroupCount() {
        return mNumber;
    }

    @Override
    public void onGroupVolumeChanged(int zoneId, int groupId, int flags) {
        mPolicyEngine.recordAuditEvent(zoneId, groupId, mCurrentGainDb);
    }

    @Override
    public void onMasterMuteChanged(int zoneId, boolean muted) {
        mPolicyEngine.recordAuditEvent(zoneId, -1, muted ? 0 : mCurrentGainDb);
    }

    @Override
    public void onZoneConfigUpdated(int zoneId, int maxGainDb) {
        synchronized (mLock) {
            if (mCurrentGainDb > maxGainDb) {
                setGroupVolume(zoneId, 0, maxGainDb, 0);
            }
        }
    }
}
