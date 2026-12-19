// AI Music Studio - Mixxx 2.6 Native 4-Stem & Companion Console MIDI Controller Script (v4)
// Supports: Transport, Sync, 14-bit Seek, Volume, Pregain, 3-band EQ, 4-Stem Volume & Mute,
// QuickEffect Filter, EffectUnit Echoverb HP, Beatloop, Loop Roll, Vinyl Brake, SoftStart, Spinback,
// Deterministic Unfocused Track Selection (PreviewDeck1 probe + SelectTrackKnob), Live Native AutoDJ
// Queue Ops (AutoDjAddTop / AutoDjAddBottom), Native WAV Recording, and Full JSON Telemetry.

var AIMusicStudio = {};
AIMusicStudio._posHi = {1: 0, 2: 0};
AIMusicStudio._brakeOn = {1: false, 2: false};
AIMusicStudio._spinOn = {1: false, 2: false};
AIMusicStudio._softOn = {1: false, 2: false};

AIMusicStudio.init = function(id, debugging) {
    print("[AIMusicStudio] Controller v4 (Mixxx 2.6 Native 4-Stems + Live Track Loader) initialized on id=" + id);
    engine.makeConnection("[Recording]", "status", function(val) {
        print("[AIMusicStudio] Recording status=" + val);
    });
    engine.makeConnection("[Channel1]", "track_loaded", function(val) {
        print("[AIMusicStudio] Deck1 track_loaded=" + val
            + " dur=" + engine.getValue("[Channel1]", "duration")
            + " stems=" + engine.getValue("[Channel1]", "stem_count"));
    });
    engine.makeConnection("[Channel2]", "track_loaded", function(val) {
        print("[AIMusicStudio] Deck2 track_loaded=" + val
            + " dur=" + engine.getValue("[Channel2]", "duration")
            + " stems=" + engine.getValue("[Channel2]", "stem_count"));
    });
    // Ensure Tracks view is sorted deterministically by Track # (1..31) ascending on startup
    engine.setValue("[Library]", "clear_search", 1);
    engine.setValue("[Playlist]", "SelectPlaylist", -30);
    engine.setValue("[Library]", "sort_column", 9);
    engine.setValue("[Library]", "sort_order", 0);
};

AIMusicStudio.shutdown = function() {
    print("[AIMusicStudio] Controller v4 shutdown");
};

AIMusicStudio._deckGroup = function(deck) { return "[Channel" + deck + "]"; };
AIMusicStudio._eqGroup = function(deck) { return "[EqualizerRack1_[Channel" + deck + "]_Effect1]"; };
AIMusicStudio._qfxGroup = function(deck) { return "[QuickEffectRack1_[Channel" + deck + "]]"; };
AIMusicStudio._fxUnitGroup = function(deck) { return "[EffectRack1_EffectUnit" + deck + "]"; };
AIMusicStudio._stemGroup = function(deck, idx) { return "[Channel" + deck + "_Stem" + idx + "]"; };

AIMusicStudio._emitState = function() {
    var d = function(n) {
        var g = "[Channel" + n + "]";
        var eq = "[EqualizerRack1_[Channel" + n + "]_Effect1]";
        var qfx = "[QuickEffectRack1_[Channel" + n + "]]";
        var fxu = "[EffectRack1_EffectUnit" + n + "]";
        var sc = engine.getValue(g, "stem_count");
        var sv = [1, 1, 1, 1], sm = [0, 0, 0, 0];
        if (sc >= 4) {
            for (var i = 1; i <= 4; i++) {
                sv[i - 1] = Number(engine.getValue("[Channel" + n + "_Stem" + i + "]", "volume").toFixed(2));
                sm[i - 1] = engine.getValue("[Channel" + n + "_Stem" + i + "]", "mute");
            }
        }
        var qfxOn = engine.getValue(qfx, "enabled");
        var fltVal = qfxOn ? Number(engine.getValue(qfx, "super1").toFixed(2)) : 0.5;
        var echoOn = engine.getValue(fxu, "group_" + g + "_enable");
        var echoVal = echoOn ? Number(engine.getValue(fxu, "super1").toFixed(2)) : 0.0;
        return {
            play: engine.getValue(g, "play"),
            pos: Number(engine.getValue(g, "playposition").toFixed(5)),
            dur: Number(engine.getValue(g, "duration").toFixed(2)),
            bpm: Number(engine.getValue(g, "bpm").toFixed(2)),
            vol: Number(engine.getValue(g, "volume").toFixed(3)),
            pregain: Number(engine.getValue(g, "pregain").toFixed(2)),
            rate: Number(engine.getValue(g, "rate").toFixed(4)),
            sync: engine.getValue(g, "sync_enabled"),
            sync_mode: engine.getValue(g, "sync_mode"),
            quantize: engine.getValue(g, "quantize"),
            eq_low: Number(engine.getValue(eq, "parameter1").toFixed(2)),
            eq_mid: Number(engine.getValue(eq, "parameter2").toFixed(2)),
            eq_high: Number(engine.getValue(eq, "parameter3").toFixed(2)),
            filter: fltVal,
            echo: echoVal,
            loop: engine.getValue(g, "loop_enabled"),
            stems: sc,
            stem_vols: sv,
            stem_mutes: sm
        };
    };
    var state = {
        d1: d(1),
        d2: d(2),
        xf: Number(engine.getValue("[Master]", "crossfader").toFixed(3)),
        master_gain: Number(engine.getValue("[Master]", "gain").toFixed(2)),
        autodj: engine.getValue("[AutoDJ]", "enabled"),
        rec: engine.getValue("[Recording]", "status"),
        preview_dur: Number(engine.getValue("[PreviewDeck1]", "duration").toFixed(2))
    };
    print("[AIMusicStudio] STATE " + JSON.stringify(state));
};

AIMusicStudio.onCC = function(channel, control, value, status, group) {
    var deck = 0;
    var sub = -1;

    if (control >= 10 && control <= 19) { deck = 1; sub = control - 10; }
    else if (control >= 20 && control <= 29) { deck = 2; sub = control - 20; }
    else if (control >= 40 && control <= 46) { deck = 1; sub = 100 + (control - 40); }
    else if (control >= 50 && control <= 56) { deck = 2; sub = 100 + (control - 50); }
    else if (control >= 60 && control <= 67) { deck = 1; sub = 200 + (control - 60); }
    else if (control >= 70 && control <= 77) { deck = 2; sub = 200 + (control - 70); }
    else if (control >= 80 && control <= 86) { deck = 1; sub = 300 + (control - 80); }
    else if (control >= 90 && control <= 96) { deck = 2; sub = 300 + (control - 90); }

    if (deck > 0) {
        var g = AIMusicStudio._deckGroup(deck);
        var eq = AIMusicStudio._eqGroup(deck);
        var qfx = AIMusicStudio._qfxGroup(deck);
        var fxu = AIMusicStudio._fxUnitGroup(deck);

        if (sub === 0) {
            engine.setValue(g, "play", value >= 64 ? 1 : 0);
        } else if (sub === 1) {
            if (value >= 64) engine.setValue(g, "playposition", 0.0);
        } else if (sub === 2) {
            engine.setValue(g, "sync_enabled", value >= 64 ? 1 : 0);
        } else if (sub === 3) {
            engine.setValue(g, "volume", value / 127.0);
        } else if (sub === 4) {
            engine.setValue(eq, "parameter1", value / 64.0);
        } else if (sub === 5) {
            engine.setValue(eq, "parameter2", value / 64.0);
        } else if (sub === 6) {
            engine.setValue(eq, "parameter3", value / 64.0);
        } else if (sub === 7) {
            engine.setValue(g, "playposition", (value / 127.0) * 0.99);
        } else if (sub === 8) {
            engine.setValue(g, "rate", (value - 64) / 63.0);
        } else if (sub === 9) {
            if (value >= 64) engine.setValue(g, "LoadSelectedTrack", 1);
        } else if (sub === 100) {
            var superVal = (value === 64) ? 0.5 : (value / 127.0);
            engine.setValue(qfx, "enabled", value === 64 ? 0 : 1);
            engine.setValue(qfx, "super1", superVal);
        } else if (sub === 101) {
            var routeKey = "group_" + g + "_enable";
            if (value === 0) {
                engine.setValue(fxu, routeKey, 0);
                engine.setValue(fxu, "mix", 0.0);
                engine.setValue(fxu, "super1", 0.0);
            } else {
                engine.setValue(fxu, routeKey, 1);
                engine.setValue("[EffectRack1_EffectUnit" + deck + "_Effect1]", "enabled", 1);
                engine.setValue("[EffectRack1_EffectUnit" + deck + "_Effect2]", "enabled", 1);
                engine.setValue("[EffectRack1_EffectUnit" + deck + "_Effect3]", "enabled", 1);
                engine.setValue(fxu, "mix", 1.0);
                engine.setValue(fxu, "super1", value / 127.0);
            }
        } else if (sub === 102) {
            if (value === 4) engine.setValue(g, "beatloop_4_activate", 1);
            else if (value === 8) engine.setValue(g, "beatloop_8_activate", 1);
            else if (value === 104) engine.setValue(g, "beatloop_4_toggle", 1);
            else if (value === 108) engine.setValue(g, "beatloop_8_toggle", 1);
            else if (value === 0 && engine.getValue(g, "loop_enabled") > 0) engine.setValue(g, "reloop_toggle", 1);
        } else if (sub === 103) {
            engine.setValue(g, "pregain", value / 64.0);
        } else if (sub === 104) {
            engine.setValue(g, "keylock", value >= 64 ? 1 : 0);
        } else if (sub === 105) {
            engine.setValue(g, "quantize", value >= 64 ? 1 : 0);
        } else if (sub === 106) {
            engine.setValue(g, "sync_mode", value >= 64 ? 2 : 0);
        } else if (sub >= 200 && sub <= 203) {
            var sIdx = (sub - 200) + 1;
            engine.setValue(AIMusicStudio._stemGroup(deck, sIdx), "volume", value / 127.0);
        } else if (sub >= 204 && sub <= 207) {
            var mIdx = (sub - 204) + 1;
            engine.setValue(AIMusicStudio._stemGroup(deck, mIdx), "mute", value >= 64 ? 1 : 0);
        } else if (sub === 300) {
            if (value === 0) {
                if (AIMusicStudio._brakeOn[deck]) {
                    engine.brake(deck, false);
                    AIMusicStudio._brakeOn[deck] = false;
                }
            } else {
                AIMusicStudio._brakeOn[deck] = true;
                engine.brake(deck, true, Math.max(0.25, value / 32.0));
            }
        } else if (sub === 301) {
            if (value === 0) {
                if (AIMusicStudio._spinOn[deck]) {
                    engine.spinback(deck, false);
                    AIMusicStudio._spinOn[deck] = false;
                }
            } else {
                AIMusicStudio._spinOn[deck] = true;
                engine.spinback(deck, true, Math.max(0.5, value / 32.0), -10.0);
            }
        } else if (sub === 302) {
            var rolls = ["0.25", "0.5", "1", "2", "4"];
            for (var r = 0; r < rolls.length; r++) {
                engine.setValue(g, "beatlooproll_" + rolls[r] + "_activate", 0);
            }
            if (value >= 1 && value <= 5) {
                engine.setValue(g, "beatlooproll_" + rolls[value - 1] + "_activate", 1);
            }
        } else if (sub === 303) {
            AIMusicStudio._posHi[deck] = value;
        } else if (sub === 304) {
            var p14 = ((AIMusicStudio._posHi[deck] << 7) | value) / 16383.0;
            engine.setValue(g, "playposition", Math.max(0.0, Math.min(0.999, p14)));
        } else if (sub === 305) {
            if (value >= 64) engine.setValue(g, "beatsync_phase", 1);
        } else if (sub === 306) {
            if (value === 0) {
                if (AIMusicStudio._softOn[deck]) {
                    engine.softStart(deck, false);
                    AIMusicStudio._softOn[deck] = false;
                }
            } else {
                AIMusicStudio._softOn[deck] = true;
                engine.softStart(deck, true, Math.max(0.5, value / 32.0));
            }
        }
        return;
    }

    if (control === 30) {
        var xf = Math.max(-1.0, Math.min(1.0, (value - 64) / 63.0));
        engine.setValue("[Master]", "crossfader", xf);
    } else if (control === 31) {
        engine.setValue("[Master]", "gain", value / 64.0);
    } else if (control === 32) {
        var recStatus = engine.getValue("[Recording]", "status");
        if (value >= 64 && recStatus === 0) {
            engine.setValue("[Recording]", "toggle_recording", 1);
            print("[AIMusicStudio] Recording START requested");
        } else if (value < 64 && recStatus !== 0) {
            engine.setValue("[Recording]", "toggle_recording", 1);
            print("[AIMusicStudio] Recording STOP requested");
        }
    } else if (control === 33) {
        // Unfocused-safe direct track table movement via [Playlist] SelectTrackKnob
        var delta = value - 64;
        if (delta !== 0) {
            engine.setValue("[Playlist]", "SelectTrackKnob", delta);
        }
    } else if (control === 34) {
        engine.setValue("[AutoDJ]", "enabled", value >= 64 ? 1 : 0);
        print("[AIMusicStudio] AutoDJ enabled=" + (value >= 64 ? 1 : 0));
    } else if (control === 35) {
        if (value >= 64) engine.setValue("[AutoDJ]", "fade_now", 1);
    } else if (control === 36) {
        if (value >= 64) engine.setValue("[AutoDJ]", "skip_next", 1);
    } else if (control === 37) {
        // Library view prep & silent PreviewDeck1 track-identity probe
        if (value === 1) {
            engine.setValue("[Library]", "clear_search", 1);
            engine.setValue("[Playlist]", "SelectPlaylist", -30);
            engine.setValue("[Library]", "sort_column", 9);
            engine.setValue("[Library]", "sort_order", 0);
        } else if (value === 2) {
            engine.setValue("[PreviewDeck1]", "play", 0);
            engine.setValue("[PreviewDeck1]", "LoadSelectedTrack", 1);
            engine.setValue("[PreviewDeck1]", "play", 0);
        } else if (value === 3) {
            // Select Auto DJ view in Mixxx GUI so user sees queue updates live
            engine.setValue("[Playlist]", "SelectPlaylist", -30);
            engine.setValue("[Playlist]", "SelectNextPlaylist", 1);
        }
    } else if (control === 38) {
        // Live in-memory AutoDJ queue insertion on currently selected library row
        if (value >= 96) {
            engine.setValue("[Library]", "AutoDjAddTop", 1);
        } else if (value >= 32) {
            engine.setValue("[Library]", "AutoDjAddReplace", 1);
        } else if (value >= 1) {
            engine.setValue("[Library]", "AutoDjAddBottom", 1);
        }
    } else if (control === 99) {
        AIMusicStudio._emitState();
    }
};
