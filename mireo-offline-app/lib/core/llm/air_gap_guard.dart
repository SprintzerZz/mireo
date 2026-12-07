class AirGapViolationException implements Exception {
  AirGapViolationException(this.message);

  final String message;

  @override
  String toString() => 'AirGapViolationException: $message';
}

/// Enforces pure-offline air-gap guarantees:
/// 1. Only local loopback URLs (127.0.0.1 / localhost / ::1) may be contacted when strict mode is enabled.
/// 2. Optional deterministic PII masking before injecting text into local prompts.
class AirGapGuard {
  static const Set<String> _loopbackHosts = {
    '127.0.0.1',
    'localhost',
    '::1',
  };

  static final RegExp _phoneRe = RegExp(r'(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)');
  static final RegExp _idCardRe =
      RegExp(r'(?<!\d)(\d{4})\d{10}(\d{3}[\dXx])(?!\d)');
  static final RegExp _bankCardRe = RegExp(r'(?<!\d)(\d{4})\d{8,12}(\d{4})(?!\d)');

  static bool isLoopbackUrl(String rawUrl) {
    final trimmed = rawUrl.trim();
    if (trimmed.isEmpty) return false;
    final uri = Uri.tryParse(trimmed);
    if (uri == null) return false;
    if (uri.scheme != 'http' && uri.scheme != 'https') return false;
    if (uri.userInfo.isNotEmpty) return false;
    final host = uri.host.toLowerCase();
    return _loopbackHosts.contains(host);
  }

  static Uri validateEndpoint(String rawUrl, {required bool strictLoopbackOnly}) {
    final trimmed = rawUrl.trim();
    final uri = Uri.tryParse(trimmed);
    if (uri == null || (uri.scheme != 'http' && uri.scheme != 'https') || uri.host.isEmpty) {
      throw AirGapViolationException('无效的本地推理地址：$rawUrl');
    }
    if (strictLoopbackOnly && !isLoopbackUrl(trimmed)) {
      throw AirGapViolationException(
        '离线隐私防线已拦截非本机回环地址（${uri.host}）。纯离线版仅允许连接 127.0.0.1 / localhost / ::1。',
      );
    }
    return uri;
  }

  static String maskPii(String input) {
    var out = input.replaceAllMapped(
      _phoneRe,
      (m) => '${m.group(1)}****${m.group(2)}',
    );
    out = out.replaceAllMapped(
      _idCardRe,
      (m) => '${m.group(1)}**********${m.group(2)}',
    );
    out = out.replaceAllMapped(
      _bankCardRe,
      (m) => '${m.group(1)}********${m.group(2)}',
    );
    return out;
  }
}
