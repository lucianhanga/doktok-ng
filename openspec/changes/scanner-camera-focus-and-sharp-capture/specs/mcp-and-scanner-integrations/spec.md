## ADDED Requirements

### Requirement: PWA camera autofocus and tap refocus control
The live PWA viewfinder SHALL request continuous autofocus on camera open where the active camera reports focus-mode support, and tapping the viewfinder image SHALL request focus at the tapped point using point-of-interest focus when supported or an autofocus trigger fallback. Focus status SHALL appear in the existing viewfinder footer without adding vertical height, and manual capture MUST never be blocked while focusing or on unsupported devices.

#### Scenario: Continuous autofocus requested on supported camera open
- **GIVEN** an active rear-camera stream whose track reports a continuous focus mode in its capabilities
- **WHEN** the live viewfinder opens and attaches the stream
- **THEN** the scanner requests continuous autofocus on the active camera track
- **AND** the viewfinder footer shows the current focus state alongside page-edge status in the existing footer row

#### Scenario: Tap viewfinder maps letterboxed coordinates to focus point
- **GIVEN** a live viewfinder video rendered with aspect-ratio letterboxing or pillarboxing and a track reporting point-of-interest support
- **WHEN** the user taps inside the visible video area of the viewfinder
- **THEN** the tap position is converted to normalized 0-to-1 camera coordinates relative to the visible video frame and a focus request at that point is applied to the track
- **AND** the footer briefly indicates tap focus before returning to the steady-state focus status

#### Scenario: Tap fallback and unsupported or failing focus never block shutter
- **GIVEN** a track without point-of-interest support but with focus-mode support, or a track without focus capabilities, or a track whose focus constraint update rejects
- **WHEN** the user taps the viewfinder or presses the manual shutter while focusing or after a rejected focus update
- **THEN** capable tracks fall back to a single-shot or re-armed autofocus request while unsupported tracks do nothing on tap and report no focus control available
- **AND** rejected focus updates surface only non-fatal footer status and manual shutter captures immediately

### Requirement: PWA manual focus mode and distance control
The live viewfinder SHALL show a compact `AF`/`MF` toggle beside the existing `Auto` toggle and a manual focus-distance slider only when the active camera reports manual focus and a valid focus-distance range. Slider bounds and steps MUST derive from device minimum, maximum and step values, apply to the running camera without restarting the stream, and release focus lock back to autofocus on switch to `AF`, retake or close. Constraint errors MUST be handled non-fatally.

#### Scenario: Controls hidden on devices without manual focus range
- **GIVEN** an active camera track that omits manual focus mode or a finite minimum, maximum and positive step focus-distance range (such as mobile WebKit browsers)
- **WHEN** the live viewfinder renders its footer
- **THEN** neither the `AF`/`MF` toggle nor the focus-distance slider is rendered and the existing Auto toggle and footer layout remain compact and usable

#### Scenario: Slider bounds and live updates derive from device range
- **GIVEN** a track reporting manual focus and focus-distance minimum 0, maximum 1, step 0.05 (or another arbitrary non-zero step and non-zero minimum)
- **WHEN** the user switches to `MF` and moves the focus-distance slider to a position along its track
- **THEN** slider minimum, maximum and step are mapped from the reported capability values and the corresponding device distance value is applied to the running camera track without stopping tracks or reacquiring a stream
- **AND** any intermediate step offset is normalized by the device step and minimum rather than assuming a 0-to-1 unit range

#### Scenario: Switching back to AF, retaking or closing releases focus lock
- **GIVEN** manual focus mode is active with a non-default focus distance applied
- **WHEN** the user switches back to `AF`, takes a photo and enters review, or closes or leaves the live viewfinder
- **THEN** the scanner releases the manual focus lock back to continuous autofocus where supported (and never sends stale manual distance values on a newly opened stream)
- **AND** stream tracks and viewfinder resources are cleaned up as before when closing, retaking into review or switching to the native camera app

#### Scenario: Rejected manual focus update is non-fatal
- **GIVEN** a track advertising manual focus whose focus constraint update rejects on a slider move or mode toggle
- **WHEN** the scanner applies the manual focus or autofocus request
- **THEN** the failure is caught without unmounting the scanner or stopping the stream and a non-blocking focus status or note is shown while capture remains available

### Requirement: PWA sharp still capture and focus-aware auto-capture
When supported, manual and auto capture SHALL use camera still-photo capture with automatic fallback to the live preview frame on absence or error. Auto-capture MUST also require converged text-edge sharpness within a 3-second settle window after corner stability; manual capture is never sharpness-blocked and shows a non-blocking Retake/Keep hint when blurry. Existing 1800 px crop cap, filters, matrix cleanup, 40 MB guard and native camera fallback MUST be preserved.

#### Scenario: Still-photo capture used when supported with preview fallback on failure
- **GIVEN** a live camera track where camera still-photo capture is supported, versus absent or rejecting with an error
- **WHEN** the user presses the manual shutter or auto-capture triggers
- **THEN** the supported path captures a full-resolution still photo as the scan source (scaled by the existing source cap for corner mapping) and on absence or capture error the live video preview frame is captured instead without interrupting the scanner session
- **AND** perspective crop to 1800 px PDF long edge, rotation and filters, matrix cleanup, the 40 MB upload guard and the native camera-app fallback when live viewfinder is unavailable remain unchanged

#### Scenario: Auto-capture held until text-edge sharpness converges then fires once
- **GIVEN** Auto is on, page corners are detected and remain within the 3.5% drift stability threshold, and text-edge sharpness in the page region is still rising or not yet converged after corner stability begins
- **WHEN** live frames are analyzed after the initial capture cooldown and during corner stability hold
- **THEN** auto-capture does not fire on corner stability alone while sharpness is unconverged and fires once sharpness has converged within a bounded settle window of 3 seconds (or does not fire if corners destabilize or page is lost first)
- **AND** sharpness measurements are computed on a small interior region of roughly 160 to 240 px maximum side with every allocated vision matrix released so live analysis at roughly 5 Hz leaks no memory

#### Scenario: Blurry manual capture shows non-blocking review hint with Retake and Keep
- **GIVEN** a manual shutter capture whose measured text-edge sharpness is below the blur threshold, versus a sharp capture or one where sharpness measurement is unavailable
- **WHEN** the capture opens the review screen for a newly captured page
- **THEN** low-sharpness captures show a non-blocking hint noting the photo may be out of focus alongside the existing Retake and Keep & next page actions, and the user may retake immediately via Retake or continue via Keep & next page without any modal block
- **AND** sharp captures show no blur hint and editing an existing saved page from the page manager never shows the capture blur hint
