#pragma once

#include <cstdint>
#include <memory>
#include <mutex>

#include "VhalPropertyClient.h"

namespace android {
namespace hardware {
namespace automotive {
namespace audio {

class VehicleAudioHal {
public:
    explicit VehicleAudioHal(std::shared_ptr<vhal::VhalPropertyClient> vhalClient);
    ~VehicleAudioHal() = default;

    bool initialize();
    int32_t applyGain(int32_t gainDb);
    int32_t applyGain(int32_t zoneId, int32_t gainDb, bool forceSync);
    void setMuted(bool muted);
    int32_t getCurrentGainDb() const;

private:
    int32_t clampGain(int32_t gainDb) const;

    std::shared_ptr<vhal::VhalPropertyClient> mVhalClient;
    mutable std::mutex mLock;
    int32_t mNumber;
    int32_t mCurrentGainDb;
    int32_t mActiveZoneId;
    bool mIsMuted;
};

}  // namespace audio
}  // namespace automotive
}  // namespace hardware
}  // namespace android
