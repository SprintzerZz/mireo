import 'package:flutter/material.dart';

import 'core/state/offline_app_store.dart';
import 'features/engine/local_engine_screen.dart';
import 'features/hub/offline_hub_screen.dart';
import 'features/memory/offline_memory_screen.dart';

class MireoOfflineApp extends StatefulWidget {
  const MireoOfflineApp({super.key, this.storeOverride});

  final OfflineAppStore? storeOverride;

  @override
  State<MireoOfflineApp> createState() => _MireoOfflineAppState();
}

class _MireoOfflineAppState extends State<MireoOfflineApp>
    with WidgetsBindingObserver {
  late final OfflineAppStore _store;
  late final bool _ownsStore;
  int _tabIndex = 0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _ownsStore = widget.storeOverride == null;
    _store = widget.storeOverride ?? OfflineAppStore();
    if (_ownsStore) {
      _store.init();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _store.handleAppLifecycleChanged(state);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    if (_ownsStore) {
      _store.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final scheme = ColorScheme.fromSeed(
      seedColor: const Color(0xFF0F766E),
      surface: const Color(0xFFF7F8F6),
    );

    return MaterialApp(
      title: 'Mireo 本地离线版',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: scheme,
        scaffoldBackgroundColor: const Color(0xFFF7F8F6),
        cardTheme: CardThemeData(
          elevation: 0,
          color: Colors.white,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: scheme.outlineVariant.withAlpha(140)),
          ),
        ),
      ),
      home: AnimatedBuilder(
        animation: _store,
        builder: (context, _) {
          if (!_store.initialized) {
            return const Scaffold(
              body: Center(child: CircularProgressIndicator()),
            );
          }

          final pages = [
            OfflineHubScreen(
              store: _store,
              onJumpToEngineTab: () => setState(() => _tabIndex = 2),
            ),
            OfflineMemoryScreen(store: _store),
            LocalEngineScreen(store: _store),
          ];

          return Scaffold(
            body: IndexedStack(index: _tabIndex, children: pages),
            bottomNavigationBar: NavigationBar(
              selectedIndex: _tabIndex,
              onDestinationSelected: (idx) => setState(() => _tabIndex = idx),
              destinations: const [
                NavigationDestination(
                  icon: Icon(Icons.verified_user_outlined),
                  selectedIcon: Icon(Icons.verified_user_rounded),
                  label: '本地总管',
                ),
                NavigationDestination(
                  icon: Icon(Icons.menu_book_outlined),
                  selectedIcon: Icon(Icons.menu_book_rounded),
                  label: '离线记忆',
                ),
                NavigationDestination(
                  icon: Icon(Icons.memory_outlined),
                  selectedIcon: Icon(Icons.memory_rounded),
                  label: '端侧模型',
                ),
              ],
            ),
          );
        },
      ),
    );
  }
}
