#include "VehicleAudioHal.h"

#include <algorithm>

namespace android {
namespace hardware {
namespace automotive {
namespace audio {

namespace {
constexpr int32_t kMinGainDb = 0;
constexpr int32_t kMaxGainDb = 100;
}  // namespace

VehicleAudioHal::VehicleAudioHal(std::shared_ptr<vhal::VhalPropertyClient> vhalClient)
    : mVhalClient(std::move(vhalClient)),
      mNumber(4),
      mCurrentGainDb(50),
      mActiveZoneId(0),
      mIsMuted(false) {}

bool VehicleAudioHal::initialize() {
    std::lock_guard<std::mutex> guard(mLock);
    if (!mVhalClient) {
        return false;
    }
    if (!mVhalClient->isConnected()) {
        if (!mVhalClient->connect()) {
            return false;
        }
    }
    auto state = mVhalClient->readZoneState(mActiveZoneId);
    mCurrentGainDb = clampGain(state.gainDb);
    mIsMuted = state.muted;
    return true;
}

int32_t VehicleAudioHal::applyGain(int32_t gainDb) {
    return applyGain(mActiveZoneId, gainDb, false);
}

int32_t VehicleAudioHal::applyGain(int32_t zoneId, int32_t gainDb, bool forceSync) {
    std::lock_guard<std::mutex> guard(mLock);
    int32_t safeGain = clampGain(gainDb);
    mActiveZoneId = zoneId;
    mCurrentGainDb = safeGain;

    if (mVhalClient && (forceSync || !mIsMuted)) {
        mVhalClient->writeAudioGain(zoneId, safeGain);
    }
    return mCurrentGainDb;
}

void VehicleAudioHal::setMuted(bool muted) {
    std::lock_guard<std::mutex> guard(mLock);
    mIsMuted = muted;
    if (mVhalClient) {
        int32_t target = muted ? 0 : mCurrentGainDb;
        mVhalClient->writeAudioGain(mActiveZoneId, target);
    }
}

int32_t VehicleAudioHal::getCurrentGainDb() const {
    std::lock_guard<std::mutex> guard(mLock);
    return mCurrentGainDb;
}

int32_t VehicleAudioHal::clampGain(int32_t gainDb) const {
    return std::max(kMinGainDb, std::min(kMaxGainDb, gainDb));
}

}  // namespace audio
}  // namespace automotive
}  // namespace hardware
}  // namespace android
