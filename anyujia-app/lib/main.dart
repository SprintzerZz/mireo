import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const AnyujiaApp());
}

class AnyujiaApi {
  AnyujiaApi({String baseUrl = 'http://10.0.2.2:8888', this.accessToken})
      : _baseUrl = _trimSlash(baseUrl);

  String _baseUrl;
  String? accessToken;

  String get baseUrl => _baseUrl;

  void update({String? baseUrl, String? token}) {
    if (baseUrl != null && baseUrl.trim().isNotEmpty) {
      _baseUrl = _trimSlash(baseUrl);
    }
    if (token != null) {
      accessToken = token.isEmpty ? null : token;
    }
  }

  static String _trimSlash(String s) {
    final t = s.trim();
    return t.endsWith('/') ? t.substring(0, t.length - 1) : t;
  }

  Map<String, String> _headers() => {
        'Content-Type': 'application/json; charset=utf-8',
        if (accessToken != null && accessToken!.isNotEmpty) 'accessToken': accessToken!,
      };

  dynamic _unwrap(http.Response resp) {
    final text = utf8.decode(resp.bodyBytes);
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: $text');
    }
    final decoded = jsonDecode(text);
    if (decoded is Map<String, dynamic> && decoded.containsKey('code')) {
      final code = decoded['code'];
      if (code != 200) {
        throw Exception(decoded['message']?.toString() ?? '请求失败($code)');
      }
      return decoded['data'];
    }
    return decoded;
  }

  Future<Map<String, dynamic>> login(String userName, String password) async {
    final r = await http.post(
      Uri.parse('$_baseUrl/login'),
      headers: _headers(),
      body: jsonEncode({'terminal': 1, 'userName': userName, 'password': password}),
    );
    return Map<String, dynamic>.from(_unwrap(r) as Map);
  }

  Future<void> register(String userName, String password, String nickName) async {
    final r = await http.post(
      Uri.parse('$_baseUrl/register'),
      headers: _headers(),
      body: jsonEncode({'userName': userName, 'password': password, 'nickName': nickName}),
    );
    _unwrap(r);
  }

  Future<Map<String, dynamic>> selfInfo() async {
    final r = await http.get(Uri.parse('$_baseUrl/user/self'), headers: _headers());
    return Map<String, dynamic>.from(_unwrap(r) as Map);
  }

  Future<List<Map<String, dynamic>>> searchHouses({String keyword = ''}) async {
    final r = await http.post(
      Uri.parse('$_baseUrl/house/search'),
      headers: _headers(),
      body: jsonEncode({
        'pageNo': 1,
        'pageSize': 20,
        if (keyword.trim().isNotEmpty) 'keyword': keyword.trim(),
      }),
    );
    final data = _unwrap(r);
    if (data is Map && data['records'] is List) {
      return (data['records'] as List)
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
    }
    return const [];
  }

  Future<List<Map<String, dynamic>>> listTenantContracts() async {
    final r = await http.get(
      Uri.parse('$_baseUrl/contract/tenant/list?pageNo=1&pageSize=20'),
      headers: _headers(),
    );
    final data = _unwrap(r);
    if (data is Map && data['records'] is List) {
      return (data['records'] as List)
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
    }
    return const [];
  }

  Future<List<Map<String, dynamic>>> listLandlordContracts() async {
    final r = await http.get(
      Uri.parse('$_baseUrl/contract/landlord/list?pageNo=1&pageSize=20'),
      headers: _headers(),
    );
    final data = _unwrap(r);
    if (data is Map && data['records'] is List) {
      return (data['records'] as List)
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
    }
    return const [];
  }

  Future<Map<String, dynamic>> getContractDetail(String id) async {
    final r = await http.get(Uri.parse('$_baseUrl/contract/find/$id'), headers: _headers());
    return Map<String, dynamic>.from(_unwrap(r) as Map);
  }

  Future<Map<String, dynamic>> fetchOAuthConsent({
    required String clientId,
    required String redirectUri,
    required String scope,
  }) async {
    final uri = Uri.parse('$_baseUrl/open/oauth/authorize').replace(queryParameters: {
      'client_id': clientId,
      'redirect_uri': redirectUri,
      'scope': scope,
    });
    final r = await http.get(uri, headers: _headers());
    return Map<String, dynamic>.from(_unwrap(r) as Map);
  }

  Future<Map<String, dynamic>> approveOAuth({
    required String clientId,
    required String redirectUri,
    required String scope,
    required String codeChallenge,
    required String codeChallengeMethod,
    required String state,
  }) async {
    final r = await http.post(
      Uri.parse('$_baseUrl/open/oauth/approve'),
      headers: _headers(),
      body: jsonEncode({
        'clientId': clientId,
        'redirectUri': redirectUri,
        'scope': scope,
        'codeChallenge': codeChallenge,
        'codeChallengeMethod': codeChallengeMethod,
        'state': state,
      }),
    );
    return Map<String, dynamic>.from(_unwrap(r) as Map);
  }

  Future<int> revokeOAuth({String clientId = 'personal-agent-mobile'}) async {
    final uri = Uri.parse('$_baseUrl/open/oauth/revoke').replace(queryParameters: {
      'client_id': clientId,
    });
    final r = await http.post(uri, headers: _headers());
    final data = _unwrap(r);
    if (data is Map && data['revokedCount'] is num) {
      return (data['revokedCount'] as num).toInt();
    }
    return 0;
  }
}

class AnyujiaApp extends StatefulWidget {
  const AnyujiaApp({super.key, this.skipAsyncInit = false});

  final bool skipAsyncInit;

  @override
  State<AnyujiaApp> createState() => _AnyujiaAppState();
}

class _AnyujiaAppState extends State<AnyujiaApp> {
  static const _method = MethodChannel('com.anyujia/deeplink');
  static const _events = EventChannel('com.anyujia/deeplink_events');
  static const _kBaseUrl = 'anyujia_base_url';
  static const _kToken = 'anyujia_token';
  static const _kUserName = 'anyujia_username';

  final AnyujiaApi _api = AnyujiaApi();
  final GlobalKey<NavigatorState> _navKey = GlobalKey<NavigatorState>();
  final GlobalKey<ScaffoldMessengerState> _messengerKey = GlobalKey<ScaffoldMessengerState>();

  StreamSubscription? _linkSub;
  bool _initialized = false;
  bool _loading = false;
  String? _userName;
  Map<String, dynamic>? _selfUser;
  List<Map<String, dynamic>> _houses = const [];
  List<Map<String, dynamic>> _tenantContracts = const [];
  List<Map<String, dynamic>> _landlordContracts = const [];
  Uri? _pendingOAuthUri;
  String? _pendingContractId;
  int _tabIndex = 0;

  bool get _isLoggedIn => _api.accessToken != null && _api.accessToken!.isNotEmpty;

  @override
  void initState() {
    super.initState();
    if (widget.skipAsyncInit) {
      _initialized = true;
    } else {
      _init();
    }
  }

  @override
  void dispose() {
    _linkSub?.cancel();
    super.dispose();
  }

  Future<void> _init() async {
    final prefs = await SharedPreferences.getInstance();
    final savedUrl = prefs.getString(_kBaseUrl) ?? 'http://10.0.2.2:8888';
    final savedToken = prefs.getString(_kToken);
    _userName = prefs.getString(_kUserName);
    _api.update(baseUrl: savedUrl, token: savedToken);

    if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
      try {
        final initial = await _method.invokeMethod<String>('getInitialLink');
        if (initial != null && initial.isNotEmpty) {
          _queueIncomingUri(initial);
        }
        _linkSub = _events.receiveBroadcastStream().listen((event) {
          if (event is String && event.isNotEmpty) {
            _queueIncomingUri(event);
            _processPendingLinkIfReady();
          }
        });
      } catch (_) {}
    }

    if (mounted) {
      setState(() => _initialized = true);
    }

    if (_isLoggedIn) {
      await _refreshAll();
      _processPendingLinkIfReady();
    }
  }

  void _queueIncomingUri(String raw) {
    final uri = Uri.tryParse(raw);
    if (uri == null) return;
    if (uri.host == 'oauth' && uri.path.contains('authorize')) {
      setState(() => _pendingOAuthUri = uri);
    } else if (uri.host == 'contract' && uri.pathSegments.isNotEmpty) {
      setState(() => _pendingContractId = uri.pathSegments.first);
    }
  }

  void _processPendingLinkIfReady() {
    if (!_isLoggedIn) return;
    if (_pendingOAuthUri != null) {
      final uri = _pendingOAuthUri!;
      _pendingOAuthUri = null;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        _openOAuthConsent(uri);
      });
      return;
    }
    if (_pendingContractId != null) {
      final cid = _pendingContractId!;
      _pendingContractId = null;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        _openContractDetailById(cid);
      });
    }
  }

  void _toast(String msg) {
    _messengerKey.currentState?.showSnackBar(SnackBar(content: Text(msg)));
  }

  Future<void> _refreshAll() async {
    if (!_isLoggedIn) return;
    setState(() => _loading = true);
    try {
      final results = await Future.wait([
        _api.selfInfo(),
        _api.searchHouses(),
        _api.listTenantContracts(),
        _api.listLandlordContracts(),
      ]);
      if (!mounted) return;
      setState(() {
        _selfUser = results[0] as Map<String, dynamic>;
        _houses = results[1] as List<Map<String, dynamic>>;
        _tenantContracts = results[2] as List<Map<String, dynamic>>;
        _landlordContracts = results[3] as List<Map<String, dynamic>>;
      });
    } catch (e) {
      _toast('同步 anyujia 数据失败：$e');
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<bool> _login({
    required String serverUrl,
    required String userName,
    required String password,
  }) async {
    setState(() => _loading = true);
    try {
      _api.update(baseUrl: serverUrl);
      final data = await _api.login(userName, password);
      final token = data['accessToken']?.toString() ?? '';
      if (token.isEmpty) throw Exception('未返回 accessToken');
      _api.update(token: token);
      _userName = userName;
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_kBaseUrl, _api.baseUrl);
      await prefs.setString(_kToken, token);
      await prefs.setString(_kUserName, userName);
      await _refreshAll();
      _processPendingLinkIfReady();
      return true;
    } catch (e) {
      _toast('登录失败：$e');
      return false;
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _logout() async {
    _api.update(token: '');
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_kToken);
    setState(() {
      _selfUser = null;
      _houses = const [];
      _tenantContracts = const [];
      _landlordContracts = const [];
    });
  }

  Future<void> _launchPersonalAgentContractReview(Map<String, dynamic> contract) async {
    final cid = contract['id']?.toString() ?? '';
    final cno = contract['contractNo']?.toString() ?? '';
    final uri = Uri(
      scheme: 'personalagent',
      host: 'review',
      path: '/contract',
      queryParameters: {
        'contract_id': cid,
        'contract_no': cno,
        'provider': 'anyujia',
      },
    );
    final ok = await launchUrl(uri, mode: LaunchMode.externalApplication);
    if (!ok) {
      _toast('未能唤起 Personal Agent，请确认已安装 Personal Agent App');
    }
  }

  Future<void> _openPersonalAgentHome() async {
    final ok = await launchUrl(
      Uri.parse('personalagent://open'),
      mode: LaunchMode.externalApplication,
    );
    if (!ok) {
      _toast('未能唤起 Personal Agent App');
    }
  }

  Future<void> _openContractDetailById(String contractId) async {
    try {
      final detail = await _api.getContractDetail(contractId);
      final ctx = _navKey.currentContext;
      if (ctx == null || !ctx.mounted) return;
      await Navigator.of(ctx).push(
        MaterialPageRoute<void>(
          builder: (_) => _ContractDetailPage(
            contract: detail,
            onReviewInPersonalAgent: () => _launchPersonalAgentContractReview(detail),
          ),
        ),
      );
    } catch (e) {
      _toast('加载合同 #$contractId 失败：$e');
    }
  }

  Future<void> _openOAuthConsent(Uri oauthUri) async {
    final ctx = _navKey.currentContext;
    if (ctx == null || !ctx.mounted) return;
    await Navigator.of(ctx).push(
      MaterialPageRoute<void>(
        builder: (_) => _OAuthConsentScreen(
          api: _api,
          oauthUri: oauthUri,
          userLabel: _selfUser?['nickName']?.toString() ?? _userName ?? '当前用户',
          onToast: _toast,
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'anyujia',
      navigatorKey: _navKey,
      scaffoldMessengerKey: _messengerKey,
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        useMaterial3: true,
        colorScheme: ColorScheme.fromSeed(seedColor: const Color(0xFF059669)),
      ),
      home: !_initialized
          ? const Scaffold(body: Center(child: CircularProgressIndicator()))
          : !_isLoggedIn
              ? _LoginScreen(
                  initialUrl: _api.baseUrl,
                  initialUserName: _userName ?? '',
                  hasPendingOAuth: _pendingOAuthUri != null,
                  loading: _loading,
                  onLogin: _login,
                  onRegister: (url, u, p, nick) async {
                    _api.update(baseUrl: url);
                    await _api.register(u, p, nick);
                    _toast('注册成功，请登录 anyujia');
                  },
                )
              : Scaffold(
                  appBar: AppBar(
                    title: Text(
                      _tabIndex == 0
                          ? 'anyujia · 找房'
                          : _tabIndex == 1
                              ? 'anyujia · 电子合同'
                              : 'anyujia · Agent 联动',
                    ),
                    actions: [
                      IconButton(
                        tooltip: '刷新',
                        onPressed: _loading ? null : _refreshAll,
                        icon: const Icon(Icons.refresh_rounded),
                      ),
                    ],
                  ),
                  body: _tabIndex == 0
                      ? _HouseListTab(houses: _houses, onRefresh: _refreshAll)
                      : _tabIndex == 1
                          ? _ContractListTab(
                              tenantContracts: _tenantContracts,
                              landlordContracts: _landlordContracts,
                              onRefresh: _refreshAll,
                              onTapContract: (c) => _openContractDetailById(c['id'].toString()),
                              onQuickReview: _launchPersonalAgentContractReview,
                            )
                          : _AgentLinkTab(
                              userName: _selfUser?['nickName']?.toString() ?? _userName ?? '用户',
                              baseUrl: _api.baseUrl,
                              onOpenPersonalAgent: _openPersonalAgentHome,
                              onRevokeOAuth: () async {
                                try {
                                  final n = await _api.revokeOAuth();
                                  _toast('已撤销 Personal Agent 授权（共清理 $n 条令牌）');
                                } catch (e) {
                                  _toast('撤销失败：$e');
                                }
                              },
                              onLogout: _logout,
                            ),
                  bottomNavigationBar: NavigationBar(
                    selectedIndex: _tabIndex,
                    onDestinationSelected: (i) => setState(() => _tabIndex = i),
                    destinations: const [
                      NavigationDestination(
                        icon: Icon(Icons.home_work_outlined),
                        selectedIcon: Icon(Icons.home_work_rounded),
                        label: '找房',
                      ),
                      NavigationDestination(
                        icon: Icon(Icons.description_outlined),
                        selectedIcon: Icon(Icons.description_rounded),
                        label: '合同',
                      ),
                      NavigationDestination(
                        icon: Icon(Icons.hub_outlined),
                        selectedIcon: Icon(Icons.hub_rounded),
                        label: 'Agent联动',
                      ),
                    ],
                  ),
                ),
    );
  }
}

class _LoginScreen extends StatefulWidget {
  const _LoginScreen({
    required this.initialUrl,
    required this.initialUserName,
    required this.hasPendingOAuth,
    required this.loading,
    required this.onLogin,
    required this.onRegister,
  });

  final String initialUrl;
  final String initialUserName;
  final bool hasPendingOAuth;
  final bool loading;
  final Future<bool> Function({
    required String serverUrl,
    required String userName,
    required String password,
  }) onLogin;
  final Future<void> Function(String url, String userName, String password, String nickName)
      onRegister;

  @override
  State<_LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<_LoginScreen> {
  late final TextEditingController _urlCtrl;
  late final TextEditingController _userCtrl;
  final TextEditingController _pwdCtrl = TextEditingController();
  final TextEditingController _nickCtrl = TextEditingController();
  bool _isRegister = false;

  @override
  void initState() {
    super.initState();
    _urlCtrl = TextEditingController(text: widget.initialUrl);
    _userCtrl = TextEditingController(text: widget.initialUserName);
  }

  @override
  void dispose() {
    _urlCtrl.dispose();
    _userCtrl.dispose();
    _pwdCtrl.dispose();
    _nickCtrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Icon(Icons.home_work_rounded, size: 56, color: cs.primary),
                const SizedBox(height: 12),
                Text(
                  'anyujia',
                  textAlign: TextAlign.center,
                  style: Theme.of(context)
                      .textTheme
                      .headlineMedium
                      ?.copyWith(fontWeight: FontWeight.w800, color: cs.primary),
                ),
                const SizedBox(height: 4),
                Text(
                  '安寓家租房平台 · 已支持 Personal Agent 开放授权联动',
                  textAlign: TextAlign.center,
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(color: cs.onSurfaceVariant),
                ),
                if (widget.hasPendingOAuth) ...[
                  const SizedBox(height: 14),
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: cs.primaryContainer,
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: const Text(
                      '收到 Personal Agent 的只读授权请求，请先登录你的 anyujia 账号，登录后将自动进入授权确认页。',
                      style: TextStyle(fontSize: 13),
                    ),
                  ),
                ],
                const SizedBox(height: 20),
                TextField(
                  controller: _urlCtrl,
                  decoration: const InputDecoration(
                    labelText: 'anyujia 服务端地址 (box-im im-platform)',
                    hintText: 'http://10.0.2.2:8888',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _userCtrl,
                  decoration: const InputDecoration(
                    labelText: '用户名',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: _pwdCtrl,
                  obscureText: true,
                  decoration: const InputDecoration(
                    labelText: '密码',
                    border: OutlineInputBorder(),
                  ),
                ),
                if (_isRegister) ...[
                  const SizedBox(height: 12),
                  TextField(
                    controller: _nickCtrl,
                    decoration: const InputDecoration(
                      labelText: '昵称',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                const SizedBox(height: 18),
                FilledButton(
                  onPressed: widget.loading
                      ? null
                      : () async {
                          final u = _userCtrl.text.trim();
                          final p = _pwdCtrl.text;
                          if (u.isEmpty || p.isEmpty) return;
                          if (_isRegister) {
                            await widget.onRegister(
                              _urlCtrl.text.trim(),
                              u,
                              p,
                              _nickCtrl.text.trim().isEmpty ? u : _nickCtrl.text.trim(),
                            );
                            setState(() => _isRegister = false);
                          } else {
                            await widget.onLogin(
                              serverUrl: _urlCtrl.text.trim(),
                              userName: u,
                              password: p,
                            );
                          }
                        },
                  child: Text(widget.loading ? '请稍候…' : (_isRegister ? '注册 anyujia 账号' : '登录 anyujia')),
                ),
                TextButton(
                  onPressed: () => setState(() => _isRegister = !_isRegister),
                  child: Text(_isRegister ? '已有账号？返回登录' : '没有账号？注册一个新账号'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _HouseListTab extends StatelessWidget {
  const _HouseListTab({required this.houses, required this.onRefresh});

  final List<Map<String, dynamic>> houses;
  final Future<void> Function() onRefresh;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return RefreshIndicator(
      onRefresh: onRefresh,
      child: houses.isEmpty
          ? ListView(
              children: const [
                SizedBox(height: 100),
                Center(child: Text('暂无已上架房源，下拉刷新或在管理端上架房源。')),
              ],
            )
          : ListView.builder(
              padding: const EdgeInsets.all(14),
              itemCount: houses.length,
              itemBuilder: (context, i) {
                final h = houses[i];
                return Card(
                  margin: const EdgeInsets.only(bottom: 12),
                  child: ListTile(
                    leading: CircleAvatar(
                      backgroundColor: cs.primaryContainer,
                      child: Icon(Icons.apartment_rounded, color: cs.primary),
                    ),
                    title: Text(h['title']?.toString() ?? '房源 #${h['id']}'),
                    subtitle: Text(
                      '${h['city'] ?? ''}${h['district'] ?? ''} · ${h['payType'] ?? ''} · ${h['area'] ?? '-'}㎡',
                    ),
                    trailing: Text(
                      '¥${h['price'] ?? '-'}/月',
                      style: TextStyle(fontWeight: FontWeight.w700, color: cs.primary),
                    ),
                  ),
                );
              },
            ),
    );
  }
}

class _ContractListTab extends StatelessWidget {
  const _ContractListTab({
    required this.tenantContracts,
    required this.landlordContracts,
    required this.onRefresh,
    required this.onTapContract,
    required this.onQuickReview,
  });

  final List<Map<String, dynamic>> tenantContracts;
  final List<Map<String, dynamic>> landlordContracts;
  final Future<void> Function() onRefresh;
  final ValueChanged<Map<String, dynamic>> onTapContract;
  final ValueChanged<Map<String, dynamic>> onQuickReview;

  @override
  Widget build(BuildContext context) {
    final all = [...tenantContracts, ...landlordContracts];
    return RefreshIndicator(
      onRefresh: onRefresh,
      child: all.isEmpty
          ? ListView(
              children: const [
                SizedBox(height: 100),
                Center(child: Text('暂无租赁合同记录；房东发起合同后会自动同步到这里，并触发 Webhook 预警。')),
              ],
            )
          : ListView.builder(
              padding: const EdgeInsets.all(14),
              itemCount: all.length,
              itemBuilder: (context, i) {
                final c = all[i];
                return Card(
                  margin: const EdgeInsets.only(bottom: 12),
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                c['houseTitle']?.toString() ?? '合同 #${c['id']}',
                                style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 15),
                              ),
                            ),
                            Chip(
                              label: Text(c['statusText']?.toString() ?? '状态 ${c['status']}'),
                              visualDensity: VisualDensity.compact,
                            ),
                          ],
                        ),
                        const SizedBox(height: 4),
                        Text('合同号：${c['contractNo'] ?? '-'} · 月租 ¥${c['rentPrice'] ?? '-'} · 押金 ¥${c['deposit'] ?? '-'}'),
                        const SizedBox(height: 10),
                        Row(
                          children: [
                            OutlinedButton(
                              onPressed: () => onTapContract(c),
                              child: const Text('查看合同详情'),
                            ),
                            const SizedBox(width: 8),
                            FilledButton.tonalIcon(
                              onPressed: () => onQuickReview(c),
                              icon: const Icon(Icons.gavel_rounded, size: 16),
                              label: const Text('Personal Agent 审合同'),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                );
              },
            ),
    );
  }
}

class _ContractDetailPage extends StatelessWidget {
  const _ContractDetailPage({
    required this.contract,
    required this.onReviewInPersonalAgent,
  });

  final Map<String, dynamic> contract;
  final VoidCallback onReviewInPersonalAgent;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: Text('合同 #${contract['id'] ?? ''}')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Card(
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    contract['houseTitle']?.toString() ?? '租赁合同',
                    style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
                  ),
                  const SizedBox(height: 8),
                  Text('合同编号：${contract['contractNo'] ?? '-'}'),
                  Text('房源地址：${contract['houseAddress'] ?? '-'}'),
                  Text('月租金：¥${contract['rentPrice'] ?? '-'} · 押金：¥${contract['deposit'] ?? '-'}'),
                  Text('付款方式：${contract['payType'] ?? '-'}'),
                  Text('租期：${contract['startDate'] ?? '-'} 至 ${contract['endDate'] ?? '-'}'),
                  const Divider(height: 20),
                  const Text('补充条款：', style: TextStyle(fontWeight: FontWeight.w700)),
                  const SizedBox(height: 4),
                  Text(contract['terms']?.toString() ?? '无'),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),
          FilledButton.icon(
            onPressed: onReviewInPersonalAgent,
            icon: const Icon(Icons.gavel_rounded),
            label: const Text('交由 Personal Agent 法律顾问审查此合同'),
          ),
        ],
      ),
    );
  }
}

class _AgentLinkTab extends StatelessWidget {
  const _AgentLinkTab({
    required this.userName,
    required this.baseUrl,
    required this.onOpenPersonalAgent,
    required this.onRevokeOAuth,
    required this.onLogout,
  });

  final String userName;
  final String baseUrl;
  final VoidCallback onOpenPersonalAgent;
  final VoidCallback onRevokeOAuth;
  final VoidCallback onLogout;

  @override
  Widget build(BuildContext context) {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Card(
          child: ListTile(
            leading: const CircleAvatar(child: Icon(Icons.person_outline)),
            title: Text('anyujia 用户：$userName'),
            subtitle: Text('后端：$baseUrl'),
          ),
        ),
        const SizedBox(height: 14),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  '与 Personal Agent 开放授权联动',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 16),
                ),
                const SizedBox(height: 8),
                const Text(
                  '• 在 Personal Agent 咨询租房合同时，会通过 anyujia://oauth/authorize 拉起本应用完成只读授权；\n'
                  '• 授权后，Personal Agent 可四维交叉审查合同条款、房源价格、聊天口头承诺与脱敏房东信用；\n'
                  '• 在本应用的合同详情页可一键跳到 Personal Agent 发起法律风控分析。',
                  style: TextStyle(height: 1.5),
                ),
                const SizedBox(height: 14),
                Wrap(
                  spacing: 10,
                  runSpacing: 8,
                  children: [
                    FilledButton.icon(
                      onPressed: onOpenPersonalAgent,
                      icon: const Icon(Icons.auto_awesome_rounded, size: 18),
                      label: const Text('打开 Personal Agent'),
                    ),
                    OutlinedButton.icon(
                      onPressed: onRevokeOAuth,
                      icon: const Icon(Icons.link_off_rounded, size: 18),
                      label: const Text('撤销 Agent 只读授权'),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: 20),
        OutlinedButton.icon(
          onPressed: onLogout,
          icon: const Icon(Icons.logout_rounded),
          label: const Text('退出 anyujia 登录'),
        ),
      ],
    );
  }
}

class _OAuthConsentScreen extends StatefulWidget {
  const _OAuthConsentScreen({
    required this.api,
    required this.oauthUri,
    required this.userLabel,
    required this.onToast,
  });

  final AnyujiaApi api;
  final Uri oauthUri;
  final String userLabel;
  final ValueChanged<String> onToast;

  @override
  State<_OAuthConsentScreen> createState() => _OAuthConsentScreenState();
}

class _OAuthConsentScreenState extends State<_OAuthConsentScreen> {
  bool _loading = true;
  bool _submitting = false;
  String? _error;
  Map<String, dynamic>? _consent;

  @override
  void initState() {
    super.initState();
    _loadConsent();
  }

  Future<void> _loadConsent() async {
    final q = widget.oauthUri.queryParameters;
    try {
      final data = await widget.api.fetchOAuthConsent(
        clientId: q['client_id'] ?? 'personal-agent-mobile',
        redirectUri: q['redirect_uri'] ?? 'personalagent://oauth/boxim/callback',
        scope: q['scope'] ?? '',
      );
      if (!mounted) return;
      setState(() {
        _consent = data;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = '读取授权信息失败：$e';
        _loading = false;
      });
    }
  }

  Future<void> _approve() async {
    final q = widget.oauthUri.queryParameters;
    setState(() => _submitting = true);
    try {
      final res = await widget.api.approveOAuth(
        clientId: q['client_id'] ?? 'personal-agent-mobile',
        redirectUri: q['redirect_uri'] ?? 'personalagent://oauth/boxim/callback',
        scope: q['scope'] ?? '',
        codeChallenge: q['code_challenge'] ?? '',
        codeChallengeMethod: q['code_challenge_method'] ?? 'S256',
        state: q['state'] ?? '',
      );
      final redirectUrl = res['redirectUrl']?.toString() ?? '';
      if (redirectUrl.isEmpty) throw Exception('未返回回调地址');
      final launched = await launchUrl(
        Uri.parse(redirectUrl),
        mode: LaunchMode.externalApplication,
      );
      if (!mounted) return;
      if (launched) {
        Navigator.of(context).pop();
      } else {
        widget.onToast('已生成授权码，但未能自动跳回 Personal Agent：$redirectUrl');
      }
    } catch (e) {
      widget.onToast('授权确认失败：$e');
    } finally {
      if (mounted) setState(() => _submitting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final scopes = (_consent?['scopes'] as List<dynamic>? ?? const []);
    final promise = _consent?['privacyPromise']?.toString() ??
        '仅向 Personal Agent 开放只读权限，严格脱敏身份证号与手机号原值，随时可一键撤销。';

    return Scaffold(
      appBar: AppBar(title: const Text('anyujia 开放平台授权')),
      body: _loading
          ? const Center(child: CircularProgressIndicator())
          : _error != null
              ? Padding(
                  padding: const EdgeInsets.all(20),
                  child: Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      Text(_error!, style: TextStyle(color: cs.error)),
                      const SizedBox(height: 12),
                      OutlinedButton(
                        onPressed: () => Navigator.of(context).pop(),
                        child: const Text('返回'),
                      ),
                    ],
                  ),
                )
              : ListView(
                  padding: const EdgeInsets.all(20),
                  children: [
                    Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        CircleAvatar(
                          radius: 26,
                          backgroundColor: cs.primaryContainer,
                          child: Icon(Icons.home_work_rounded, color: cs.primary),
                        ),
                        const Padding(
                          padding: EdgeInsets.symmetric(horizontal: 14),
                          child: Icon(Icons.sync_alt_rounded, size: 28),
                        ),
                        const CircleAvatar(
                          radius: 26,
                          backgroundColor: Color(0xFFDBEAFE),
                          child: Icon(Icons.auto_awesome_rounded, color: Color(0xFF2563EB)),
                        ),
                      ],
                    ),
                    const SizedBox(height: 16),
                    Text(
                      'Personal Agent 请求连接你的 anyujia 账号',
                      textAlign: TextAlign.center,
                      style: Theme.of(context)
                          .textTheme
                          .titleMedium
                          ?.copyWith(fontWeight: FontWeight.w700),
                    ),
                    const SizedBox(height: 6),
                    Text(
                      '当前登录账号：${widget.userLabel}',
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                    const SizedBox(height: 16),
                    Card(
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            const Text('本次申请的只读权限：',
                                style: TextStyle(fontWeight: FontWeight.w700)),
                            const SizedBox(height: 8),
                            ...scopes.whereType<Map>().map(
                                  (s) => Padding(
                                    padding: const EdgeInsets.only(bottom: 6),
                                    child: Row(
                                      crossAxisAlignment: CrossAxisAlignment.start,
                                      children: [
                                        Icon(Icons.check_circle_outline,
                                            size: 16, color: cs.primary),
                                        const SizedBox(width: 8),
                                        Expanded(
                                          child: Text(s['description']?.toString() ??
                                              s['scope']?.toString() ??
                                              ''),
                                        ),
                                      ],
                                    ),
                                  ),
                                ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 10),
                    Container(
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: cs.primaryContainer.withAlpha(110),
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: Text(promise, style: const TextStyle(fontSize: 13)),
                    ),
                    const SizedBox(height: 20),
                    FilledButton.icon(
                      onPressed: _submitting ? null : _approve,
                      icon: const Icon(Icons.verified_user_outlined),
                      label: Text(_submitting ? '正在签发授权码…' : '同意只读授权并跳回 Personal Agent'),
                    ),
                    const SizedBox(height: 8),
                    OutlinedButton(
                      onPressed: _submitting ? null : () => Navigator.of(context).pop(),
                      child: const Text('暂不授权'),
                    ),
                  ],
                ),
    );
  }
}
