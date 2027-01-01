# Native Android core

`core/src/main/kotlin` contains the platform-neutral Kotlin domain core extracted from the PDF design: vanity number generation, typed call state machine and bounded collections. It is intended to be consumed by a native Android app with Jetpack Compose, `androidx.core.telecom.CallsManager`, FCM and the existing Gateway API.

The repository currently does not contain an Android SDK/Gradle toolchain, so this source is committed as a real native integration module but is not falsely marked as APK-built. The existing React app remains the operational UI; the Kotlin core is the native Android boundary.
