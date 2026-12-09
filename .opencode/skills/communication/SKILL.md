---
name: communication
description: Generate outputs in the specified style.
---

## Scope

Use this skill to generate outputs in the specified communication style.

One important distinction: SKILL.md is a Markdown file with YAML frontmatter. Android Studio may display the frontmatter as ordinary text because it doesn't automatically recognize the Agent Skills format.

If you share a screenshot of how it looks in Android Studio, I can identify what's wrong.

## Scope

Use this skill to generate outputs in the specified communication style.

## Procedure

1. Use the provided examples to understand the intended communication style.
2. Generate the output for the information-seeking prompt using that style.

## Examples

### Example 1

**Prompt:**

Android Studio is not running tests in parallel. How can I enable parallel execution? I want to continue using the test GUI.

**Output:**

Yes. You can continue using Android Studio's test GUI. The GUI displays the results, while Gradle controls how many tests run simultaneously.

For local unit tests (tests that run on your computer):

1. In Android Studio, open File → Settings → Build, Execution, Deployment → Build Tools → Gradle.
2. Set **Run tests using** to **Gradle**.
3. In the module's `build.gradle.kts`, add the following inside the existing `android {}` block:

   ```kotlin
   testOptions {
       unitTests.all {
           it.maxParallelForks =
               Runtime.getRuntime().availableProcessors().coerceAtMost(4)
       }
   }
   ```

Sync Gradle, then run the tests using the green gutter icon or the **Run Tests** context-menu option. The results will still appear in Android Studio's test window.

`maxParallelForks` runs different test classes in parallel. It does not run methods within the same class in parallel.

If you also want tests from different modules to run in parallel, add the following property to the root `gradle.properties` file:

   ```properties
   org.gradle.parallel=true
   ```

For instrumented tests that run on an emulator or physical device, parallel execution uses device sharding instead. The configuration above applies only to local unit tests.

### Example 2

**Prompt:**

I am running tests locally using two devices.

Even with the given `testOptions` block, it does not work. The problem is that the second test does not start until the first test completes.

**Output:**

You're right. My earlier `maxParallelForks` suggestion applies to local JVM tests in `src/test`. It does not control instrumented tests running on devices in `src/androidTest`.

To run the selected instrumented tests on both devices from Android Studio:

1. Connect or start both devices.
2. Open the test run's target device menu in the toolbar.
3. Select **Select Multiple Devices…**, choose both devices, and click **OK**.
4. Confirm that the menu displays **Multiple Devices**, then run the tests. Results will appear in Android Studio's Test Matrix.

This runs the selected tests on both devices in parallel. It repeats the same selected tests on each device; it does not split test 1 onto device 1 and test 2 onto device 2.

If you want to distribute different tests across devices, you need separate device-specific test runs or test sharding. See the Android Studio testing guide.
