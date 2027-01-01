package com.telua.aaos.audio;

/**
 * Sample policy engine with overloaded methods and inner builder class.
 */
public class VehiclePolicyEngine {
    public static final int DEFAULT_GAIN_DB = 45;
    private final int mMaxGainDb;
    private int mAuditCounter = 0;

    public VehiclePolicyEngine(int maxGainDb) {
        this.mMaxGainDb = maxGainDb;
    }

    public int evaluateGain(int requestedGain) {
        return evaluateGain(0, requestedGain);
    }

    public int evaluateGain(int zoneId, int requestedGain) {
        int cap = zoneId == 0 ? mMaxGainDb : Math.min(mMaxGainDb, 80);
        if (requestedGain < 0) {
            return 0;
        }
        return Math.min(requestedGain, cap);
    }

    public int applyRequest(GainRequest request) {
        mAuditCounter++;
        return evaluateGain(request.mZoneId, request.mTargetGain);
    }

    public void recordAuditEvent(int zoneId, int groupId, int gainDb) {
        mAuditCounter++;
    }

    public int getDefaultGainDb() {
        return DEFAULT_GAIN_DB;
    }

    public GainBuilder newBuilder() {
        return new GainBuilder();
    }

    public static class GainRequest {
        public final int mZoneId;
        public final int mGroupId;
        public final int mTargetGain;

        public GainRequest(int zoneId, int groupId, int targetGain) {
            this.mZoneId = zoneId;
            this.mGroupId = groupId;
            this.mTargetGain = targetGain;
        }
    }

    public static class GainBuilder {
        private int mZoneId = 0;
        private int mGroupId = 0;
        private int mTargetGain = DEFAULT_GAIN_DB;

        public GainBuilder setZoneId(int zoneId) {
            this.mZoneId = zoneId;
            return this;
        }

        public GainBuilder setGroupId(int groupId) {
            this.mGroupId = groupId;
            return this;
        }

        public GainBuilder setTargetGain(int targetGain) {
            this.mTargetGain = targetGain;
            return this;
        }

        public GainRequest build() {
            return new GainRequest(mZoneId, mGroupId, mTargetGain);
        }
    }
}
