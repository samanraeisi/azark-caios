// haven_mobile/App.tsx

import React, { useState, useEffect, useRef } from 'react';
import {
  SafeAreaView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
  ScrollView,
  KeyboardAvoidingView,
  Platform,
} from 'react-native';
import { AzarkBrainEngine } from './src/core/llm/BrainEngine';

/**
 * Interface defining the structure of a chat message.
 */
interface Message {
  role: 'user' | 'assistant';
  content: string;
}

export default function App() {
  const [isEngineReady, setIsEngineReady] = useState<boolean>(false);
  const [modelStatus, setModelStatus] = useState<string>('Checking the pinned model manifest...');
  const [messages, setMessages] = useState<Message[]>([]);
  const [inputText, setInputText] = useState<string>('');
  const [isGenerating, setIsGenerating] = useState<boolean>(false);
  const scrollViewRef = useRef<ScrollView>(null);

  useEffect(() => {
    /**
     * Initializes the cognitive engine on component mount.
     */
    const initializeBrain = async () => {
      try {
        const engine = AzarkBrainEngine.getInstance();
        await engine.initialize('qwen2.5-0.5b-instruct-q4_k_m.gguf');
        setIsEngineReady(true);
      } catch (error) {
        setModelStatus(error instanceof Error ? error.message : 'Model verification failed.');
      }
    };
    
    initializeBrain();

    return () => {
      // Safely release system memory when the application is closed
      AzarkBrainEngine.getInstance().releaseMemory();
    };
  }, []);

  /**
   * Handles user input submission and triggers the callback-based response.
   */
  const handleSend = async () => {
    if (!inputText.trim() || isGenerating || !isEngineReady) return;

    const userMsg = inputText.trim();
    setInputText('');
    setMessages((prev) => [...prev, { role: 'user', content: userMsg }]);
    setIsGenerating(true);

    // Append an empty assistant message block to act as a target for the incoming stream
    setMessages((prev) => [...prev, { role: 'assistant', content: '' }]);

    try {
      const engine = AzarkBrainEngine.getInstance();
      const systemPrompt = "You are Azark Personal Brain, a highly intelligent, precise, and offline cognitive operating system.";
      
      // Call the engine and pass a callback function to handle real-time tokens
      await engine.generateReasoning(userMsg, systemPrompt, (chunk) => {
        setMessages((prev) => {
          const newMessages = [...prev];
          newMessages[newMessages.length - 1].content += chunk;
          return newMessages;
        });
      });
      
    } catch (error) {
      console.error("Generation error:", error);
      setMessages((prev) => [...prev, { role: 'assistant', content: '[Error: Cognitive engine failed to generate response.]' }]);
    } finally {
      setIsGenerating(false);
    }
  };

  return (
    <SafeAreaView style={styles.container}>
      <View style={styles.header}>
        <Text style={styles.headerText}>AZARK HAVEN</Text>
        <View style={styles.statusContainer}>
          <View style={isEngineReady ? styles.statusDotReady : styles.statusDotUnavailable} />
          <Text style={styles.statusText}>{isEngineReady ? 'VERIFIED MODEL READY' : modelStatus}</Text>
        </View>
      </View>

      <ScrollView 
        ref={scrollViewRef}
        style={styles.chatArea}
        contentContainerStyle={styles.chatContent}
        onContentSizeChange={() => scrollViewRef.current?.scrollToEnd({ animated: true })}
      >
        {messages.map((msg, index) => (
          <View key={index} style={msg.role === 'user' ? styles.userMessage : styles.botMessage}>
            <Text style={styles.messageText}>{msg.content}</Text>
          </View>
        ))}
      </ScrollView>

      <KeyboardAvoidingView 
        behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
        style={styles.inputContainer}
      >
        <TextInput
          style={styles.input}
          placeholder={isEngineReady ? "Type a message..." : "Model unavailable until verified"}
          placeholderTextColor="#666"
          value={inputText}
          onChangeText={setInputText}
          editable={isEngineReady && !isGenerating}
          multiline
        />
        <TouchableOpacity 
          style={[styles.sendButton, (!isEngineReady || isGenerating) && styles.sendButtonDisabled]} 
          onPress={handleSend}
          disabled={!isEngineReady || isGenerating}
        >
          <Text style={styles.sendButtonText}>Send</Text>
        </TouchableOpacity>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0f0f13',
  },
  header: {
    padding: 16,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    borderBottomWidth: 1,
    borderBottomColor: '#222',
  },
  headerText: {
    color: '#fff',
    fontSize: 18,
    fontWeight: 'bold',
    letterSpacing: 2,
  },
  statusDotReady: {
    width: 10,
    height: 10,
    borderRadius: 5,
    backgroundColor: '#00ffcc',
  },
  statusContainer: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'flex-end',
    gap: 8,
    marginLeft: 12,
  },
  statusDotUnavailable: {
    width: 10,
    height: 10,
    borderRadius: 5,
    backgroundColor: '#ff4444',
  },
  statusText: {
    color: '#b8b8c2',
    fontSize: 10,
    flexShrink: 1,
    textAlign: 'right',
  },
  chatArea: {
    flex: 1,
  },
  chatContent: {
    padding: 16,
    paddingBottom: 20,
  },
  userMessage: {
    alignSelf: 'flex-end',
    backgroundColor: '#2a2a35',
    padding: 12,
    borderRadius: 12,
    borderBottomRightRadius: 4,
    marginBottom: 12,
    maxWidth: '80%',
  },
  botMessage: {
    alignSelf: 'flex-start',
    backgroundColor: '#1a1a24',
    padding: 12,
    borderRadius: 12,
    borderBottomLeftRadius: 4,
    marginBottom: 12,
    maxWidth: '85%',
    borderWidth: 1,
    borderColor: '#2a2a35',
  },
  messageText: {
    color: '#e0e0e0',
    fontSize: 15,
    lineHeight: 22,
  },
  inputContainer: {
    flexDirection: 'row',
    padding: 12,
    borderTopWidth: 1,
    borderTopColor: '#222',
    backgroundColor: '#0f0f13',
  },
  input: {
    flex: 1,
    backgroundColor: '#1a1a24',
    color: '#fff',
    borderRadius: 20,
    paddingHorizontal: 16,
    paddingTop: 12,
    paddingBottom: 12,
    maxHeight: 100,
    fontSize: 15,
  },
  sendButton: {
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#00ffcc',
    borderRadius: 20,
    paddingHorizontal: 16,
    marginLeft: 8,
  },
  sendButtonDisabled: {
    backgroundColor: '#333',
  },
  sendButtonText: {
    color: '#000',
    fontWeight: 'bold',
  },
});