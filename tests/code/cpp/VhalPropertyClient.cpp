#include "VhalPropertyClient.h"

namespace android {
namespace hardware {
namespace automotive {
namespace vhal {

VhalPropertyClient::VhalPropertyClient(const std::string& serviceName)
    : mServiceName(serviceName),
      mConnected(false),
      mLastZoneId(0),
      mLastGainDb(0) {}

bool VhalPropertyClient::connect() {
    if (mServiceName.empty()) {
        return false;
    }
    mConnected.store(true);
    return true;
}

bool VhalPropertyClient::writeAudioGain(int32_t zoneId, int32_t gainDb) {
    if (!mConnected.load()) {
        return false;
    }
    mLastZoneId = zoneId;
    mLastGainDb = gainDb;
    return true;
}

VhalZoneState VhalPropertyClient::readZoneState(int32_t zoneId) const {
    VhalZoneState state{};
    state.zoneId = zoneId;
    state.gainDb = (zoneId == mLastZoneId) ? mLastGainDb : 0;
    state.muted = (state.gainDb == 0);
    return state;
}

bool VhalPropertyClient::isConnected() const {
    return mConnected.load();
}

}  // namespace vhal
}  // namespace automotive
}  // namespace hardware
}  // namespace android
