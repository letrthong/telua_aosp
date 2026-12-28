#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# tests/test_search_quality_benchmark.py — End-to-end Search Quality Benchmark
# measuring Hit@1, Hit@3, Hit@5, and MRR@5 across 25 realistic AOSP/Java/C++/Doc
# engineering questions using the real CodeStructureEngine chunker, real
# ShardBM25Index, and real merge_hybrid_rrf fusion.
# ==============================================================================

import math
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = REPO_ROOT / "web"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from ai.code_structure_engine import CodeStructureEngine
from ai.db.bm25_index import ShardBM25Index, merge_hybrid_rrf
from ai.db.reranker import candidate_pool_size, rerank_hits

# ------------------------------------------------------------------------------
# Realistic 15-file multi-language AOSP/AAOS & Embedded engineering corpus
# ------------------------------------------------------------------------------
BENCHMARK_CORPUS: Dict[str, str] = {
    "services/audio/CarAudioFocusManager.java": """
package android.car.audio;

public class CarAudioFocusManager {
    private final Object mFocusLock = new Object();

    public int requestAudioFocus(String clientId, int usage, int focusGain) {
        synchronized (mFocusLock) {
            if (usage == USAGE_ASSISTANCE_NAVIGATION_GUIDANCE) {
                applyDuckingToMediaStreams(clientId, 0.25f);
            }
            return AUDIOFOCUS_REQUEST_GRANTED;
        }
    }

    public void abandonAudioFocus(String clientId) {
        synchronized (mFocusLock) {
            restoreDuckedMediaVolume(clientId);
            notifyFocusLossCleared(clientId);
        }
    }

    private void applyDuckingToMediaStreams(String requester, float duckGain) {
        setVolumeGroupGain(MEDIA_GROUP_ID, duckGain);
    }
}
""",
    "hal/vehicle/VehicleHalClient.cpp": """
#include "VhalPropertyIds.h"

namespace aaos::vhal {

bool VehicleHalClient::subscribeVhalProperty(int32_t propId, float sampleRateHz) {
    if (sampleRateHz <= 0.0f) {
        return false;
    }
    SubscribeOptions opt{};
    opt.propId = propId;
    opt.sampleRate = sampleRateHz;
    return mService->subscribe(mCallback, {opt}).isOk();
}

int32_t VehicleHalClient::getGearSelection() {
    auto val = mService->get(VHAL_PROP_GEAR_SELECTION);
    return val.has_value() ? val->int32Values[0] : GEAR_UNKNOWN;
}

}  // namespace aaos::vhal
""",
    "hal/vehicle/VhalPropertyIds.h": """
#pragma once
#include <cstdint>

constexpr int32_t VHAL_PROP_GEAR_SELECTION = 0x11400400;
constexpr int32_t VHAL_PROP_IGNITION_STATE = 0x11400409;
constexpr int32_t VHAL_PROP_PERF_VEHICLE_SPEED = 0x11600207;
constexpr int32_t VHAL_PROP_EV_BATTERY_LEVEL = 0x11600309;
""",
    "services/power/CarPowerPolicyService.java": """
package android.car.power;

public class CarPowerPolicyService {
    public void applyPowerPolicy(String policyId) {
        if ("system_power_policy_no_user_interaction".equals(policyId)) {
            disableComponent(POWER_COMPONENT_DISPLAY);
            disableComponent(POWER_COMPONENT_AUDIO);
            disableComponent(POWER_COMPONENT_WIFI);
        }
        persistActivePowerPolicy(policyId);
    }

    public void enterDeepSleepSuspendToRam() {
        notifyListeners(STATE_SUSPEND_ENTER);
        writeSysfsPowerState("mem");
    }
}
""",
    "services/bluetooth/BluetoothHandsfreeController.java": """
package android.car.bluetooth;

public class BluetoothHandsfreeController {
    public void onScoAudioStateChanged(String deviceAddr, int prevState, int newState) {
        if (newState == STATE_AUDIO_DISCONNECTED) {
            logWarning("Bluetooth SCO audio disconnected during active phone call: " + deviceAddr);
            fallbackToHandsetSpeakerRoute();
        }
    }

    public boolean connectHfpClientProfile(String macAddress) {
        return mHfpClient.connect(macAddress);
    }
}
""",
    "native/diag/DiagnosticLogDaemon.cpp": """
#include <string>

class DiagnosticLogDaemon {
public:
    void flushRingBufferToDisk(const std::string& outPath) {
        std::lock_guard<std::mutex> lock(mBufMutex);
        writeCompressedDltFrames(outPath, mRingBuffer);
        mRingBuffer.clear();
    }

    void rotateDiagnosticLogs(int maxFiles) {
        pruneOldestDltArchives(maxFiles);
    }
};
""",
    "services/core/BinderThreadPoolGuard.java": """
package android.car.core;

public class BinderThreadPoolGuard {
    /**
     * Never invoke synchronous cross-process Binder IPC while holding an internal mutex lock.
     * Release mStateLock before calling external ICarService callbacks to prevent lock inversion deadlock.
     */
    public void dispatchCallbackSafely(Runnable ipcAction) {
        final Object snapshot;
        synchronized (mStateLock) {
            snapshot = copyStateSnapshot();
        }
        // Safe: lock is released before synchronous Binder IPC
        ipcAction.run();
    }
}
""",
    "docs/security/SelinuxPolicyGuide.md": """
# SELinux Policy & AVC Denial Troubleshooting Guide

When debugging `avc: denied { read write }` audit logs in `dmesg` or `logcat`:
1. Run `telua sec avc` to collect all recent SELinux denials.
2. Identify the source domain (`scontext`), target type (`tcontext`), and class (`tclass`).
3. Add the minimal `allow` rule in `sepolicy/vendor/<service>.te` instead of using permissive mode.
4. Never grant broad `unconfined` or `sysfs:file write` permissions in production user builds.
""",
    "config/audio/AudioRoutingConfig.xml": """
<carAudioConfiguration version="2">
    <zones>
        <zone name="primary zone" isPrimary="true" audioZoneId="0">
            <volumeGroups>
                <group name="media_group">
                    <device address="bus0_media_out">
                        <context context="music"/>
                    </device>
                </group>
                <group name="nav_group">
                    <device address="bus1_navigation_out">
                        <context context="navigation"/>
                    </device>
                </group>
            </volumeGroups>
        </zone>
    </zones>
</carAudioConfiguration>
""",
    "services/thermal/ThermalThrottlingMonitor.java": """
package android.car.thermal;

public class ThermalThrottlingMonitor {
    public void onTemperatureThresholdCrossed(String sensorName, float celsius) {
        if (celsius >= 85.0f) {
            reduceCpuMaxFrequency(CPU_CLUSTER_BIG, 1200000);
            dimClusterDisplayBacklight(0.6f);
        }
        if (celsius >= 98.0f) {
            triggerEmergencyThermalShutdown(sensorName, celsius);
        }
    }
}
""",
    "native/watchdog/WatchdogHealthChecker.cpp": """
class WatchdogHealthChecker {
public:
    void onClientHeartbeatTimeout(const std::string& halName, int elapsedSec) {
        logFatal("Watchdog timeout rebooting stalled HAL thread: " + halName);
        dumpNativeStackTraces(halName);
        if (elapsedSec > 60) {
            terminateStalledProcess(halName);
        }
    }
};
""",
    "services/display/DisplayBrightnessController.java": """
package android.car.display;

public class DisplayBrightnessController {
    public void setLinearBrightnessPercent(int displayId, int percent) {
        int clamped = Math.max(5, Math.min(100, percent));
        float gamma = convertPercentToGammaCurve(clamped);
        applyBacklightPwmDutyCycle(displayId, gamma);
    }

    public void onAmbientLightLuxChanged(float lux) {
        updateAutoBrightnessCurve(lux);
    }
}
""",
    "services/media/MediaSessionRouter.java": """
package android.car.media;

public class MediaSessionRouter {
    public void dispatchSteeringWheelKeyEvent(int keyCode) {
        if (keyCode == KEYCODE_MEDIA_NEXT) {
            mActiveTransportControls.skipToNext();
        } else if (keyCode == KEYCODE_MEDIA_PLAY_PAUSE) {
            togglePlaybackState();
        }
    }
}
""",
    "native/can/CanBusFrameParser.cpp": """
#include <cstdint>

struct CanFrame {
    uint32_t arbitrationId;
    uint8_t dlc;
    uint8_t payload[8];
};

bool parseCanBusFrame(const CanFrame& frame, double& outWheelSpeedKph) {
    if (frame.arbitrationId != 0x214 || frame.dlc < 4) {
        return false;
    }
    uint16_t raw = (static_cast<uint16_t>(frame.payload[0]) << 8) | frame.payload[1];
    outWheelSpeedKph = raw * 0.01;
    return true;
}
""",
    "tools/ota/OtaUpdateVerifier.py": """
import hashlib

def verify_ota_signature(payload_path: str, expected_sha256: str) -> bool:
    \"\"\"Verify A/B OTA update package SHA-256 checksum and RSA payload signature before flashing.\"\"\"
    h = hashlib.sha256()
    with open(payload_path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest().lower() == expected_sha256.strip().lower()
""",
}

# 25 realistic benchmark queries: (query_text, expected_rel_path)
BENCHMARK_QUERIES: List[Tuple[str, str]] = [
    # Exact symbol & method lookups
    ("abandonAudioFocus", "services/audio/CarAudioFocusManager.java"),
    ("applyDuckingToMediaStreams", "services/audio/CarAudioFocusManager.java"),
    ("subscribeVhalProperty", "hal/vehicle/VehicleHalClient.cpp"),
    ("getGearSelection", "hal/vehicle/VehicleHalClient.cpp"),
    ("VHAL_PROP_EV_BATTERY_LEVEL", "hal/vehicle/VhalPropertyIds.h"),
    ("VHAL_PROP_IGNITION_STATE", "hal/vehicle/VhalPropertyIds.h"),
    ("enterDeepSleepSuspendToRam", "services/power/CarPowerPolicyService.java"),
    ("connectHfpClientProfile", "services/bluetooth/BluetoothHandsfreeController.java"),
    ("flushRingBufferToDisk", "native/diag/DiagnosticLogDaemon.cpp"),
    ("dispatchCallbackSafely", "services/core/BinderThreadPoolGuard.java"),
    ("reduceCpuMaxFrequency", "services/thermal/ThermalThrottlingMonitor.java"),
    ("onClientHeartbeatTimeout", "native/watchdog/WatchdogHealthChecker.cpp"),
    ("applyBacklightPwmDutyCycle", "services/display/DisplayBrightnessController.java"),
    ("dispatchSteeringWheelKeyEvent", "services/media/MediaSessionRouter.java"),
    ("parseCanBusFrame", "native/can/CanBusFrameParser.cpp"),
    ("verify_ota_signature", "tools/ota/OtaUpdateVerifier.py"),
    # Natural-language / conceptual / debugging queries
    ("how does audio focus ducking handle navigation guidance volume", "services/audio/CarAudioFocusManager.java"),
    ("system_power_policy_no_user_interaction disable display wifi", "services/power/CarPowerPolicyService.java"),
    ("bluetooth sco audio disconnected during active phone call fallback", "services/bluetooth/BluetoothHandsfreeController.java"),
    ("prevent lock inversion deadlock holding mutex during binder ipc", "services/core/BinderThreadPoolGuard.java"),
    ("fix avc denied selinux audit log allow rule te policy", "docs/security/SelinuxPolicyGuide.md"),
    ("bus1_navigation_out volumeGroups primary zone audio routing", "config/audio/AudioRoutingConfig.xml"),
    ("emergency thermal shutdown cpu temperature threshold crossed", "services/thermal/ThermalThrottlingMonitor.java"),
    ("watchdog timeout rebooting stalled hal thread dump stack traces", "native/watchdog/WatchdogHealthChecker.cpp"),
    ("can frame arbitrationId 0x214 wheel speed kph decoding", "native/can/CanBusFrameParser.cpp"),
]

_TOK_RE = re.compile(r"[a-zA-Z0-9_]+")


def _cosine_bow_vector_hits(
    query_text: str,
    corpus_chunks: List[Tuple[str, str, dict]],
    n_results: int = 10,
) -> List[dict]:
    """Deterministic lightweight bag-of-subtokens cosine ranker simulating the dense vector branch."""
    def _subtokens(txt: str) -> Dict[str, float]:
        counts: Dict[str, float] = {}
        for raw in _TOK_RE.findall(txt):
            # Split camelCase & snake_case so semantic-like subwords match cleanly
            parts = re.sub(r"([a-z])([A-Z])", r"\1_\2", raw).lower().split("_")
            for p in parts:
                if len(p) >= 2:
                    counts[p] = counts.get(p, 0.0) + 1.0
        return counts

    q_vec = _subtokens(query_text)
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
    hits: List[dict] = []
    for doc_id, text, meta in corpus_chunks:
        d_vec = _subtokens(text)
        dot = sum(qv * d_vec.get(k, 0.0) for k, qv in q_vec.items())
        if dot <= 0.0:
            continue
        d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
        cos = dot / (q_norm * d_norm)
        hits.append({
            "id": doc_id,
            "text": text,
            "meta": meta,
            "distance": max(0.0, 1.0 - cos),
            "shard": "aosp_aaos__a16",
            "search_engine": "vector",
        })
    hits.sort(key=lambda h: h["distance"])
    return hits[:n_results]


class TestSearchQualityBenchmark(unittest.TestCase):
    """Benchmark Hit@1, Hit@3, Hit@5, and MRR@5 on 25 AOSP/Embedded engineering queries."""

    def test_hit_at_5_benchmark_bm25_and_hybrid_rrf(self):
        # 1. Chunk the 15-file corpus using the real CodeStructureEngine
        all_chunks: List[Tuple[str, str, dict]] = []
        for rel_path, content in BENCHMARK_CORPUS.items():
            ext = Path(rel_path).suffix.lower()
            meta = {
                "source_id": "bench_a16",
                "source_name": "Benchmark A16",
                "project": "aosp_aaos",
                "aosp_version": "a16",
                "rel_path": rel_path,
                "name": Path(rel_path).name,
                "ext": ext,
                "visibility": "public",
                "is_private": False,
            }
            if ext in {".java", ".cpp", ".h", ".py"}:
                chunks = CodeStructureEngine.chunk_code_for_vector_db(content, rel_path, meta, max_chunk_chars=4000)
                for ch in chunks:
                    all_chunks.append((ch["id"], ch["document"], ch["metadata"]))
            else:
                doc_id = f"doc_{re.sub(r'[^a-zA-Z0-9_]', '_', rel_path)}"
                doc = f"FILE: {rel_path}\n\n{content}"
                all_chunks.append((doc_id, doc, meta))

        self.assertGreaterEqual(len(all_chunks), len(BENCHMARK_CORPUS))

        class _FakeCollection:
            def __init__(self, rows):
                self._ids = [r[0] for r in rows]
                self._docs = [r[1] for r in rows]
                self._metas = [r[2] for r in rows]

            def count(self):
                return len(self._ids)

            def get(self, limit=500, offset=0, include=None):
                end = offset + limit
                return {
                    "ids": self._ids[offset:end],
                    "documents": self._docs[offset:end],
                    "metadatas": self._metas[offset:end],
                }

        with tempfile.TemporaryDirectory() as td:
            bm25 = ShardBM25Index(Path(td), "aosp_aaos__a16")
            bm25.ensure_synced_with_collection(_FakeCollection(all_chunks))

            def _eval(mode: str) -> Tuple[float, float, float, float, List[str]]:
                h1 = h3 = h5 = 0
                mrr_sum = 0.0
                misses: List[str] = []
                for query, expected_path in BENCHMARK_QUERIES:
                    bm25_hits = bm25.query(query_text=query, n_results=10)
                    if mode == "hybrid":
                        vec_hits = _cosine_bow_vector_hits(query, all_chunks, n_results=10)
                        top5 = merge_hybrid_rrf(vec_hits, bm25_hits, alpha=0.5, n_results=5)
                    elif mode == "rerank":
                        # Same wiring as ChromaVectorDB._query_impl: wide RRF pool -> rerank -> top-5
                        bm25_hits = bm25.query(query_text=query, n_results=20)
                        vec_hits = _cosine_bow_vector_hits(query, all_chunks, n_results=20)
                        pool = merge_hybrid_rrf(vec_hits, bm25_hits, alpha=0.5, n_results=candidate_pool_size(5, mode="heuristic"))
                        top5 = rerank_hits(query, pool, 5, mode="heuristic")
                    else:
                        top5 = bm25_hits[:5]

                    returned_paths = [str((r.get("meta") or {}).get("rel_path") or "") for r in top5]
                    rank = None
                    for idx, rp in enumerate(returned_paths, 1):
                        if rp == expected_path:
                            rank = idx
                            break
                    if rank is not None:
                        if rank == 1:
                            h1 += 1
                        if rank <= 3:
                            h3 += 1
                        if rank <= 5:
                            h5 += 1
                            mrr_sum += 1.0 / rank
                    else:
                        misses.append(f"'{query}' -> expected {expected_path}, got {returned_paths[:3]}")
                n = len(BENCHMARK_QUERIES)
                return h1 / n, h3 / n, h5 / n, mrr_sum / n, misses

            bm_h1, bm_h3, bm_h5, bm_mrr, bm_misses = _eval("bm25")
            hy_h1, hy_h3, hy_h5, hy_mrr, hy_misses = _eval("hybrid")
            rr_h1, rr_h3, rr_h5, rr_mrr, rr_misses = _eval("rerank")

            print(
                f"\n[Search Quality Benchmark — {len(BENCHMARK_QUERIES)} queries / {len(all_chunks)} chunks]\n"
                f"  BM25s-only : Hit@1={bm_h1:.1%} | Hit@3={bm_h3:.1%} | Hit@5={bm_h5:.1%} | MRR@5={bm_mrr:.3f}\n"
                f"  Hybrid RRF : Hit@1={hy_h1:.1%} | Hit@3={hy_h3:.1%} | Hit@5={hy_h5:.1%} | MRR@5={hy_mrr:.3f}\n"
                f"  RRF+Rerank : Hit@1={rr_h1:.1%} | Hit@3={rr_h3:.1%} | Hit@5={rr_h5:.1%} | MRR@5={rr_mrr:.3f}"
            )

            self.assertGreaterEqual(bm_h5, 0.88, f"BM25s Hit@5 too low ({bm_h5:.1%}). Misses: {bm_misses}")
            self.assertGreaterEqual(hy_h5, 0.92, f"Hybrid RRF Hit@5 too low ({hy_h5:.1%}). Misses: {hy_misses}")
            self.assertGreaterEqual(hy_mrr, 0.85, f"Hybrid RRF MRR@5 too low ({hy_mrr:.3f}).")
            # Reranker must never regress the RRF baseline
            self.assertGreaterEqual(rr_h5, hy_h5, f"Rerank Hit@5 regressed. Misses: {rr_misses}")
            self.assertGreaterEqual(rr_mrr, hy_mrr - 1e-9, f"Rerank MRR@5 regressed ({rr_mrr:.3f} < {hy_mrr:.3f}).")


if __name__ == "__main__":
    unittest.main()
