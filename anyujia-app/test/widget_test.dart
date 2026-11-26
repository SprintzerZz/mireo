import 'package:anyujia_app/main.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('AnyujiaApp renders login screen with anyujia branding', (tester) async {
    await tester.pumpWidget(const AnyujiaApp(skipAsyncInit: true));
    await tester.pumpAndSettle();
    expect(find.text('anyujia'), findsOneWidget);
    expect(find.text('登录 anyujia'), findsOneWidget);
  });
}
