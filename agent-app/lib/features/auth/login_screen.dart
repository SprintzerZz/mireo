import 'package:flutter/material.dart';

import '../../core/state/app_store.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key, required this.store});

  final AppStore store;

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  late final TextEditingController _serverCtrl;
  final TextEditingController _phoneCtrl = TextEditingController(text: '13800138000');
  final TextEditingController _nickCtrl = TextEditingController(text: '测试用户');

  @override
  void initState() {
    super.initState();
    _serverCtrl = TextEditingController(text: widget.store.baseUrl);
  }

  @override
  void dispose() {
    _serverCtrl.dispose();
    _phoneCtrl.dispose();
    _nickCtrl.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    await widget.store.devLogin(
      serverUrl: _serverCtrl.text,
      phone: _phoneCtrl.text,
      nicknameInput: _nickCtrl.text,
    );
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Icon(Icons.auto_awesome_rounded, size: 56, color: cs.primary),
                  const SizedBox(height: 16),
                  Text(
                    'Personal Agent',
                    textAlign: TextAlign.center,
                    style: Theme.of(context).textTheme.headlineMedium?.copyWith(
                          fontWeight: FontWeight.w800,
                        ),
                  ),
                  const SizedBox(height: 6),
                  Text(
                    '你的独立多子智能体私人总管（12306 · 天气 · 租房法律联动）',
                    textAlign: TextAlign.center,
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                          color: cs.onSurfaceVariant,
                        ),
                  ),
                  const SizedBox(height: 32),
                  TextField(
                    controller: _serverCtrl,
                    decoration: const InputDecoration(
                      labelText: '后端服务地址 (agent-server)',
                      hintText: 'http://10.0.2.2:8000',
                      border: OutlineInputBorder(),
                      prefixIcon: Icon(Icons.dns_outlined),
                    ),
                  ),
                  const SizedBox(height: 14),
                  TextField(
                    controller: _phoneCtrl,
                    keyboardType: TextInputType.phone,
                    decoration: const InputDecoration(
                      labelText: '手机号（开发快速登录）',
                      border: OutlineInputBorder(),
                      prefixIcon: Icon(Icons.phone_android_outlined),
                    ),
                  ),
                  const SizedBox(height: 14),
                  TextField(
                    controller: _nickCtrl,
                    decoration: const InputDecoration(
                      labelText: '昵称',
                      border: OutlineInputBorder(),
                      prefixIcon: Icon(Icons.person_outline),
                    ),
                  ),
                  if (widget.store.errorMessage != null) ...[
                    const SizedBox(height: 12),
                    Text(
                      widget.store.errorMessage!,
                      style: TextStyle(color: cs.error, fontSize: 13),
                    ),
                  ],
                  const SizedBox(height: 22),
                  FilledButton(
                    onPressed: widget.store.loading ? null : _submit,
                    style: FilledButton.styleFrom(
                      padding: const EdgeInsets.symmetric(vertical: 15),
                    ),
                    child: widget.store.loading
                        ? const SizedBox(
                            height: 20,
                            width: 20,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          )
                        : const Text('进入私人总管'),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
