# MOVO — Release and Version Management

## 1. Purpose

Ensure customer and driver applications remain compatible with the backend while allowing administrators to control optional and mandatory updates independently of store releases.

## 2. Versioning convention

The Flutter `pubspec.yaml` contains the release version and build number:

```yaml
version: 1.3.0+16
```

- `1.3.0`: user-facing version, following `MAJOR.MINOR.PATCH`.
- `16`: monotonically increasing integer build number used for compatibility checks.

| Change | Example next release (from 1.3.0+16) |
|---|---|
| Bug fixes or small improvements | 1.3.1+17 |
| New feature | 1.4.0+17 |
| Major overhaul | 2.0.0+17 |
| Another test build of the same upcoming release | 1.3.0+17 |

Increment the version for each new public release and increment the build number for every new distribution build. Test builds of the same upcoming release may retain the version while incrementing the build number. Never reset the build counter. Customer and driver apps may maintain independent counters; policies must be scoped to app and platform.

## 3. Build and publication procedure

1. Complete changes and test the application.
2. Update `version` in `pubspec.yaml`, choosing the appropriate major, minor or patch increment and next build number.
3. Commit and push to GitHub.
4. Run the production build using Codemagic. For local Android production builds, use `flutter build appbundle --release`; for iOS on a configured macOS signing environment, use `flutter build ipa --release`.
5. Verify the actual version and build number in the generated release artifact, Codemagic build details or the store console. CI may override the values in `pubspec.yaml` using build flags; the compiled artifact is authoritative.
6. Register the release in the admin panel with its actual version, build number, app, platform and status. A submitted build is not yet a published build.
7. Submit to Google Play or App Store Connect and complete review and rollout. Update the release status as it progresses.
8. Once the build is available to the affected users, mark it published and update the latest available build in the version policy.
9. Adjust the recommended and minimum supported builds only when necessary. Do not force an update that users cannot yet obtain, including during staged rollouts.

## 4. Supabase database design

### `app_releases`

Stores release history. Suggested fields:

| Field | Type | Purpose |
|---|---|---|
| id | UUID | Primary key |
| app | Text | customer / driver |
| platform | Text | android / ios |
| version | Text | User-facing version |
| build_number | Integer | Actual compiled build |
| status | Text | draft / submitted / in_review / rolling_out / published / withdrawn |
| store_url | Text | Update destination |
| release_notes | Text | Optional summary |
| created_at | Timestamptz | Registration time |
| published_at | Timestamptz | Nullable publication time |

Enforce uniqueness on `(app, platform, build_number)`, positive build numbers and valid status values.

### `app_version_policies`

Stores one active policy per app and platform.

| Field | Type | Purpose |
|---|---|---|
| id | UUID | Primary key |
| app | Text | customer / driver |
| platform | Text | android / ios |
| latest_build | Integer | Latest available production build |
| recommended_build | Integer | Builds below this receive an optional prompt |
| minimum_supported_build | Integer | Builds below this require an update |
| update_message | Text | Optional update message |
| updated_at | Timestamptz | Last policy change |
| updated_by | UUID | Administrator identifier |

Enforce uniqueness on `(app, platform)` and `minimum_supported_build <= recommended_build <= latest_build`. Validate that the selected builds reference published releases belonging to the same app/platform. If using foreign keys, composite keys can enforce that scope. Restrict writes to authorized administrators using server-side authorization and RLS. Never expose a Supabase service-role key in Flutter.

## 5. Admin panel

Provide separate release history and policy management sections. Administrators register builds and select published releases from dropdowns instead of typing arbitrary policy numbers. Display a preview of affected builds, confirmation before raising the minimum, and policy change history.

Example policy for Customer / Android:

| Setting | Value |
|---|---|
| Latest build | 18 |
| Recommended build | 17 |
| Minimum supported build | 15 |

| Installed build | Result |
|---|---|
| 18 or above | Supported; no prompt |
| 17 | Supported; no prompt |
| 15–16 | Optional update |
| Below 15 | Mandatory update |

A build above latest may be a test build or an unregistered release; accepting it for version-gate purposes does not imply that it is authorized or verified.

## 6. Version-check endpoint

Implement a Supabase Edge Function or RPC with a stable response contract. The following is an illustrative HTTP interface, not an existing deployed route.

```http
GET /app-version/check?app=customer&platform=android&build=16
```

Server responsibilities:

1. Validate app, platform and positive integer build number.
2. Retrieve the matching policy and latest published release.
3. Evaluate the build using the configured thresholds.
4. Return the status, target version and update destination.

```text
if build < minimum_supported_build:
    status = required_update
else if build < recommended_build:
    status = optional_update
else:
    status = supported
```

Example response:

```json
{
  "status": "optional_update",
  "latest_version": "1.4.0",
  "latest_build": 18,
  "recommended_build": 17,
  "minimum_supported_build": 15,
  "store_url": "<configured store URL>",
  "message": "A new version of MOVO is available."
}
```

Keep this endpoint available without requiring a supported client build or signed-in session. Return an explicit configuration error for missing policies rather than inventing thresholds. Version metadata is client-reported and is not a security credential.

## 7. Flutter integration

Add `package_info_plus` and `url_launcher` as dependencies. Read the installed version directly from application metadata; do not manually duplicate it in local storage.

```dart
final info = await PackageInfo.fromPlatform();
final version = info.version;
final build = int.tryParse(info.buildNumber);
```

Handle an invalid build number explicitly. Send the app identifier, platform and actual build to the endpoint. Use a Riverpod repository/provider to manage the result and a global `AppUpdateGate` above normal navigation.

Check on cold startup, on foreground resume with a cooldown, and after receiving a backend `APP_UPDATE_REQUIRED` response. Recheck after returning from the store.

| Server status | Client behavior |
|---|---|
| supported | Continue normally |
| optional_update | Dismissible prompt with Update and Later actions |
| required_update | Non-dismissible update screen, with store link and retry |

Android may optionally use Google Play in-app updates. On iOS, open the configured App Store page. Do not assume the application was updated merely because the user opened the store.

## 8. Offline and backend compatibility

- Cache the last successful policy/result in Drift, keyed by app, platform and installed build; avoid applying a cached result for a previous installed build after an update.
- A network failure alone must not trigger a mandatory update. If there is no cached policy, preserve safe offline access and retry when connectivity returns.
- If a cached policy requires an update, preserve access to essential cached information and provide retry when online. Do not permit incompatible server operations.
- Enforce compatibility on protected backend operations, not only through the frontend update screen. Return a machine-readable `APP_UPDATE_REQUIRED` error where applicable. Existing direct Supabase access may require RPC/Edge Function or database-level design changes; a version-check endpoint alone does not enforce all requests.
- Deploy backward-compatible server changes first. Version RPCs or APIs when introducing breaking changes. Retire old contracts only after migration.
- For drivers with active deliveries, preserve essential delivery information and allow completion only when the old workflow remains compatible; otherwise provide an operational support path.

## 9. Initial rollout and future releases

Existing installations cannot display the update gate until they install the first build containing it. Encourage migration using existing notifications and store updates. Keep legacy backend operations compatible during the transition where feasible. Track adoption using existing analytics or new installation telemetry; legacy clients that do not report versions cannot be counted accurately by new telemetry alone.

Example policy progression:

| Event | Latest | Recommended | Minimum |
|---|---:|---:|---:|
| Initial managed release available | 15 | 15 | 15 |
| Build 16 submitted | 15 | 15 | 15 |
| Build 16 available to all affected users | 16 | 15 | 15 |
| Encourage adoption | 16 | 16 | 15 |
| Old contract no longer supported | 16 | 16 | 16 |

The initial policy applies only to clients implementing the version check. Legacy backend enforcement must be introduced separately and carefully.

## 10. Future automation

Codemagic can eventually register a successfully built/submitted release in Supabase using its actual artifact version and build number. Keep publication verification and minimum-build enforcement under administrative control. Do not automatically raise the minimum after a successful build or submission.

Shorebird code push and remote feature configuration may be added separately. They are not required for this server-controlled update mechanism. If OTA patches later become necessary for compatibility, track patch state independently of the store build number.

## 11. Release checklist

- [ ] Version and build number incremented appropriately.
- [ ] Production build and core delivery flows tested.
- [ ] Actual compiled version/build verified.
- [ ] Release record registered for the correct app/platform.
- [ ] Store review and rollout completed for affected users.
- [ ] Latest published build updated in admin.
- [ ] Optional/mandatory policies reviewed independently.
- [ ] Supported, optional, mandatory, offline and resume scenarios tested.
- [ ] Backend compatibility and active delivery handling verified.

**Core principle:** Publishing a build, registering a release and enforcing an update are separate operations.

---
Implementation note: Table names, endpoint path, response fields and sample build numbers are proposed conventions based on the release-management discussion. They are not verified against the current MOVO codebase or deployed Supabase schema.
