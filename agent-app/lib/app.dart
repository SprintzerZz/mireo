import 'package:flutter/material.dart';

import 'core/state/app_store.dart';
import 'features/agents/agent_hub_screen.dart';
import 'features/auth/login_screen.dart';
import 'features/chat/chat_screen.dart';
import 'features/connectors/connectors_screen.dart';
import 'features/reminders/reminders_screen.dart';
import 'features/wiki/wiki_screen.dart';

class PersonalAgentApp extends StatefulWidget {
  const PersonalAgentApp({super.key, this.storeOverride});

  final AppStore? storeOverride;

  @override
  State<PersonalAgentApp> createState() => _PersonalAgentAppState();
}

class _PersonalAgentAppState extends State<PersonalAgentApp> {
  late final AppStore _store;
  late final bool _ownsStore;
  final GlobalKey<NavigatorState> _navKey = GlobalKey<NavigatorState>();
  int _tabIndex = 0;

  @override
  void initState() {
    super.initState();
    _ownsStore = widget.storeOverride == null;
    _store = widget.storeOverride ?? AppStore();
    _store.addListener(_handleStoreEvents);
    if (_ownsStore) {
      _store.init();
    }
  }

  void _handleStoreEvents() {
    final targetAgent = _store.consumePendingOpenAgentKey();
    if (targetAgent != null && _store.isLoggedIn) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        final nav = _navKey.currentState;
        if (nav == null) return;
        nav.push(
          MaterialPageRoute<void>(
            builder: (_) => AnimatedBuilder(
              animation: _store,
              builder: (ctx, __) => ChatScreen(
                store: _store,
                agentKey: targetAgent,
                onEditAgent: () {
                  final a = _store.findAgent(targetAgent);
                  if (a != null) {
                    showAgentEditorSheet(ctx, store: _store, existing: a);
                  }
                },
              ),
            ),
          ),
        );
      });
    }
  }

  @override
  void dispose() {
    _store.removeListener(_handleStoreEvents);
    if (_ownsStore) {
      _store.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Personal Agent',
      navigatorKey: _navKey,
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: ColorScheme.fromSeed(seedColor: const Color(0xFF2563EB)),
      ),
      home: AnimatedBuilder(
        animation: _store,
        builder: (context, _) {
          if (!_store.initialized) {
            return const Scaffold(body: Center(child: CircularProgressIndicator()));
          }
          if (!_store.isLoggedIn) {
            return LoginScreen(store: _store);
          }

          final pages = [
            AgentHubScreen(store: _store),
            RemindersScreen(store: _store),
            WikiScreen(store: _store),
            ConnectorsScreen(store: _store),
          ];

          return Scaffold(
            body: Column(
              children: [
                if (_store.liveBannerText != null)
                  MaterialBanner(
                    content: Text(_store.liveBannerText!),
                    leading: const Icon(Icons.notifications_active_rounded),
                    actions: [
                      TextButton(
                        onPressed: () {
                          _store.clearLiveBanner();
                          setState(() => _tabIndex = 1);
                        },
                        child: const Text('查看'),
                      ),
                      TextButton(
                        onPressed: _store.clearLiveBanner,
                        child: const Text('关闭'),
                      ),
                    ],
                  ),
                Expanded(child: IndexedStack(index: _tabIndex, children: pages)),
              ],
            ),
            bottomNavigationBar: NavigationBar(
              selectedIndex: _tabIndex,
              onDestinationSelected: (idx) => setState(() => _tabIndex = idx),
              destinations: const [
                NavigationDestination(
                  icon: Icon(Icons.auto_awesome_outlined),
                  selectedIcon: Icon(Icons.auto_awesome_rounded),
                  label: '总管',
                ),
                NavigationDestination(
                  icon: Icon(Icons.notifications_outlined),
                  selectedIcon: Icon(Icons.notifications_rounded),
                  label: '提醒',
                ),
                NavigationDestination(
                  icon: Icon(Icons.menu_book_outlined),
                  selectedIcon: Icon(Icons.menu_book_rounded),
                  label: '记忆',
                ),
                NavigationDestination(
                  icon: Icon(Icons.hub_outlined),
                  selectedIcon: Icon(Icons.hub_rounded),
                  label: '连接',
                ),
              ],
            ),
          );
        },
      ),
    );
  }
}
