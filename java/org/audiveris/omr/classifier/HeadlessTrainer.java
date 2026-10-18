package org.audiveris.omr.classifier;

import org.audiveris.omr.classifier.ui.Trainer;

import java.util.List;

/**
 * Trains Audiveris's shape classifier from the global sample repository, driven from a script.
 *
 * <p>Audiveris only exposes training through its Swing Trainer window, and {@code train()} plots
 * progress through the application context, so this driver launches Audiveris's own Trainer
 * application first and then trains inside it. A display is therefore required (under WSL, WSLg
 * provides one); pass {@code -Dshasheetreader.noGui=true} to try without, which only works if a
 * future Audiveris drops the chart.
 *
 * <p>Audiveris itself is not modified. This class is compiled separately against audiveris.jar and
 * added to the classpath; it lives in Audiveris's package only to reach the package-private
 * {@code store()}.
 *
 * <p>Usage: java -cp 'lib/app/*:java/out' org.audiveris.omr.classifier.HeadlessTrainer [epochs]
 */
public class HeadlessTrainer {

    /** Seconds to wait for the Trainer application context to come up. */
    private static final int LAUNCH_TIMEOUT = 60;

    public static void main(String[] args) throws Exception {
        int epochs = args.length > 0 ? Integer.parseInt(args[0]) : 0;

        SampleRepository repo = SampleRepository.getGlobalInstance(true);
        List<Sample> samples = repo.getAllSamples();
        System.out.println("samples: " + samples.size());
        if (samples.isEmpty()) {
            System.err.println("no samples in the global repository; harvest some first");
            System.exit(2);
        }

        if (!Boolean.getBoolean("shasheetreader.noGui")) {
            launchTrainerContext();
        }

        BasicClassifier classifier = BasicClassifier.getInstance();
        int maxEpochs = epochs > 0 ? epochs : classifier.getMaxEpochs();
        System.out.println("training for " + maxEpochs + " epochs on " + samples.size() + " samples");
        long start = System.currentTimeMillis();
        classifier.train(samples, maxEpochs);
        classifier.store();
        System.out.printf("trained in %.1fs, model stored in %s%n",
                          (System.currentTimeMillis() - start) / 1000.0,
                          classifier.getTrainFolder());
        System.exit(0); // the Swing app keeps non-daemon threads alive
    }

    /** Start Audiveris's Trainer application so the training charts have a context to draw in. */
    private static void launchTrainerContext() throws InterruptedException {
        // Trainer.launch() assumes an application is already up; Trainer.main() starts one.
        Thread launcher = new Thread(() -> Trainer.main(new String[0]), "trainer-launch");
        launcher.setDaemon(true);
        launcher.start();
        for (int i = 0; i < LAUNCH_TIMEOUT * 10; i++) {
            if (applicationIsUp()) {
                Thread.sleep(2000); // let startup() finish wiring the frame
                return;
            }
            Thread.sleep(100);
        }
        throw new IllegalStateException("Trainer application did not start within "
                                        + LAUNCH_TIMEOUT + "s");
    }

    private static boolean applicationIsUp() {
        try {
            return org.jdesktop.application.Application.getInstance() != null;
        } catch (IllegalStateException notYet) {
            return false;
        }
    }
}
