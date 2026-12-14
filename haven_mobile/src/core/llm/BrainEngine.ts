// haven_mobile/src/core/llm/BrainEngine.ts

import { initLlama, LlamaContext } from 'llama.rn';
import RNFS from 'react-native-fs';
import { Platform } from 'react-native';
import {
    getModelProvisioningStatus,
    PINNED_MODEL_MANIFEST,
    verifyModelArtifact,
} from './modelManifest';

/**
 * Singleton class managing the local LLM inference engine for Azark Haven.
 * Ensures only one instance of the model resides in the mobile device's RAM,
 * preventing Out-Of-Memory (OOM) crashes on mid-range devices.
 */
export class AzarkBrainEngine {
    private static instance: AzarkBrainEngine;
    private context: LlamaContext | null = null;
    private isInitializing: boolean = false;

    /**
     * Private constructor enforces the Singleton design pattern.
     */
    private constructor() {}

    /**
     * Retrieves the single active instance of the cognitive engine.
     *
     * @returns {AzarkBrainEngine} The active engine instance.
     */
    public static getInstance(): AzarkBrainEngine {
        if (!AzarkBrainEngine.instance) {
            AzarkBrainEngine.instance = new AzarkBrainEngine();
        }
        return AzarkBrainEngine.instance;
    }

    /**
     * Verifies a manifest-pinned local GGUF artifact before initializing the model.
     *
     * @param modelId - The exact model identifier from the pinned manifest.
     */
    public getProvisioningStatus(modelId: string): { configured: boolean; message: string } {
        return getModelProvisioningStatus(modelId);
    }

    public async initialize(modelId: string): Promise<void> {
        if (this.context) {
            console.log("Model is already loaded in memory.");
            return;
        }

        if (this.isInitializing) {
            console.warn("Initialization is currently in progress...");
            return;
        }

        this.isInitializing = true;

        try {
            const status = this.getProvisioningStatus(modelId);
            if (!status.configured) throw new Error(status.message);
            const entry = PINNED_MODEL_MANIFEST.models.find((model) => model.id === modelId);
            if (!entry) throw new Error(`Model "${modelId}" is missing from the pinned manifest.`);

            const finalPath = `${RNFS.DocumentDirectoryPath.replace(/\/+$/, '')}/${entry.fileName}`;
            if (entry.source === 'android_asset') {
                if (Platform.OS !== 'android') {
                    throw new Error(`Model "${modelId}" is pinned to Android assets and cannot run on this platform.`);
                }
                if (!(await RNFS.exists(finalPath))) {
                    await RNFS.copyFileAssets(entry.fileName, finalPath);
                }
            } else if (!(await RNFS.exists(finalPath))) {
                throw new Error(`Verified model artifact is missing from application storage: ${entry.fileName}.`);
            }

            await verifyModelArtifact(
                modelId,
                finalPath,
                RNFS.DocumentDirectoryPath,
                PINNED_MODEL_MANIFEST,
                (path) => RNFS.hash(path, 'sha256')
            );

            this.context = await initLlama({
                model: finalPath,
                use_mlock: true,        // Lock the model in RAM to prevent swapping
                n_ctx: 2048,            // Safe context window for 0.5B models
                n_gpu_layers: 0,        // Force CPU execution for stability
            });
            console.log("Azark Brain initialized successfully.");
        } catch (error) {
            console.error("Failed to initialize cognitive engine: ", error);
            throw error;
        } finally {
            this.isInitializing = false;
        }
    }

    /**
     * Formats the prompt using Qwen's ChatML template and streams the response via callback.
     *
     * @param {string} userMessage - Raw input from the user.
     * @param {string} systemPrompt - Core behavior directive.
     * @param {(token: string) => void} onToken - Callback fired for each generated chunk.
     */
    public async generateReasoning(userMessage: string, systemPrompt: string, onToken: (token: string) => void): Promise<void> {
        if (!this.context) {
            throw new Error("Brain context not initialized. Call initialize() first.");
        }

        // Qwen models strictly require the ChatML formatting structure to reason correctly
        const formattedPrompt = `<|im_start|>system\n${systemPrompt}<|im_end|>\n<|im_start|>user\n${userMessage}<|im_end|>\n<|im_start|>assistant\n`;

        // The llama.rn library uses a callback function for real-time token streaming
        await this.context.completion(
            {
                prompt: formattedPrompt,
                n_predict: 256,
                temperature: 0.3
            },
            (data) => {
                // Trigger the callback in the UI layer whenever a new token is born
                if (data && data.token) {
                    onToken(data.token);
                }
            }
        );
    }

    /**
     * Safely unloads the model from RAM.
     */
    public async releaseMemory(): Promise<void> {
        if (this.context) {
            await this.context.release();
            this.context = null;
            console.log("Cognitive engine memory successfully released.");
        }
    }
}
