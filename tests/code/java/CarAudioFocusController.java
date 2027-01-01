package com.telua.aaos.audio;

/**
 * Sample AAOS audio focus controller calling CarVolumeService & VehiclePolicyEngine.
 */
public class CarAudioFocusController {
    private static final int DUCK_GAIN_DB = 20;

    private final CarVolumeService mVolumeService;
    private final VehiclePolicyEngine mPolicyEngine;
    private int mActiveFocusZone = CarVolumeService.DEFAULT_ZONE_ID;
    private boolean mDuckingActive = false;

    public CarAudioFocusController(
            CarVolumeService volumeService,
            VehiclePolicyEngine policyEngine) {
        this.mVolumeService = volumeService;
        this.mPolicyEngine = policyEngine;
    }

    public boolean requestTransientDuck(int zoneId, int groupId) {
        mActiveFocusZone = zoneId;
        mDuckingActive = true;
        int safeGain = mPolicyEngine.evaluateGain(DUCK_GAIN_DB);
        mVolumeService.setGroupVolume(zoneId, groupId, safeGain, 1);
        return true;
    }

    public void abandonFocus(int groupId) {
        mDuckingActive = false;
        int restored = mPolicyEngine.getDefaultGainDb();
        mVolumeService.setGroupVolume(groupId, restored);
    }

    public void muteActiveZone() {
        mVolumeService.setMasterMute(mActiveFocusZone, true);
    }

    public boolean isDuckingActive() {
        return mDuckingActive;
    }
}
