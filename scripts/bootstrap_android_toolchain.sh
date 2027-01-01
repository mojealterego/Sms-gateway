#!/usr/bin/env bash
set -euo pipefail

repo_root="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
toolchain_root="${OMEGA_TOOLCHAIN_ROOT:-$repo_root/.omega-artifacts}"
sdk_root="$toolchain_root/android-sdk"
mkdir -p "$toolchain_root/downloads" "$sdk_root/cmdline-tools" "$sdk_root/platforms" "$sdk_root/build-tools"

download() {
  local url="$1" output="$2" sha="$3"
  if [[ ! -f "$output" ]]; then
    curl --fail --location --retry 3 --proto '=https' --tlsv1.2 -o "$output" "$url"
  fi
  printf '%s  %s\n' "$sha" "$output" | sha256sum --check --status
}

download "https://services.gradle.org/distributions/gradle-8.13-bin.zip" \
  "$toolchain_root/downloads/gradle-8.13-bin.zip" \
  "20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78"
download "https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip" \
  "$toolchain_root/downloads/commandlinetools-linux-13114758_latest.zip" \
  "7ec965280a073311c339e571cd5de778b9975026cfcbe79f2b1cdcb1e15317ee"
download "https://dl.google.com/android/repository/platform-37.2_r02.zip" \
  "$toolchain_root/downloads/platform-37.2_r02.zip" \
  "17af98ec1427a1fed9ea278184aba71e53b87eca103655602f9fc64ef11ea4d3"
download "https://dl.google.com/android/repository/build-tools_r35_linux.zip" \
  "$toolchain_root/downloads/build-tools_r35_linux.zip" \
  "bd3a4966912eb8b30ed0d00b0cda6b6543b949d5ffe00bea54c04c81e1561d88"
mkdir -p "$toolchain_root/gradle-plugins"
download "https://dl.google.com/dl/android/maven2/com/android/tools/build/gradle/8.13.2/gradle-8.13.2.jar" \
  "$toolchain_root/gradle-plugins/gradle-8.13.2.jar" \
  "e494f7ce75ca6c1abff301d4a70b18fdd3d6af855875f4f85082bb7608f041de"
download "https://dl.google.com/dl/android/maven2/com/android/tools/build/gradle/8.13.2/gradle-8.13.2.pom" \
  "$toolchain_root/gradle-plugins/gradle-8.13.2.pom" \
  "fc7edba93c5b91ce7267fa7bfdc1fa49422efc633ac279a363e02eb0fd29bcad"
download "https://repo.maven.apache.org/maven2/org/jetbrains/kotlin/kotlin-gradle-plugin/2.2.21/kotlin-gradle-plugin-2.2.21.jar" \
  "$toolchain_root/gradle-plugins/kotlin-gradle-plugin-2.2.21.jar" \
  "166ba87b0f754b2766fd8033a6a741248411ac81a87dd97fbff56fe61401e100"

rm -rf "$toolchain_root/gradle-8.13" "$sdk_root/cmdline-tools/latest" "$sdk_root/platforms/android-37.2" "$sdk_root/build-tools/35.0.0"
unzip -q "$toolchain_root/downloads/gradle-8.13-bin.zip" -d "$toolchain_root"
unzip -q "$toolchain_root/downloads/commandlinetools-linux-13114758_latest.zip" -d "$sdk_root/cmdline-tools"
mv "$sdk_root/cmdline-tools/cmdline-tools" "$sdk_root/cmdline-tools/latest"
mkdir -p "$toolchain_root/.platform" "$toolchain_root/.build-tools"
unzip -q "$toolchain_root/downloads/platform-37.2_r02.zip" -d "$toolchain_root/.platform"
unzip -q "$toolchain_root/downloads/build-tools_r35_linux.zip" -d "$toolchain_root/.build-tools"
mv "$toolchain_root/.platform/android-37.2" "$sdk_root/platforms/android-37.2"
mv "$toolchain_root/.build-tools/android-15" "$sdk_root/build-tools/35.0.0"
rm -rf "$toolchain_root/.platform" "$toolchain_root/.build-tools"

test -x "$toolchain_root/gradle-8.13/bin/gradle"
test -f "$sdk_root/platforms/android-37.2/android.jar"
test -x "$sdk_root/build-tools/35.0.0/aapt2"
printf 'Omega Android toolchain ready: %s\n' "$toolchain_root"
