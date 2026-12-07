import '../models/offline_models.dart';

/// Deterministic zero-network, zero-LLM parser for China Railway 12306 ticket SMS texts.
class OfflineSmsParser {
  static final RegExp _trainNoRe = RegExp(
    r'(?<![A-Za-z0-9])([GDCZTKYL]\d{1,5})(?!\d)\s*次?',
    caseSensitive: false,
  );
  static final RegExp _fullDateRe =
      RegExp(r'(20\d{2})[年\-/.](\d{1,2})[月\-/.](\d{1,2})日?');
  static final RegExp _monthDayRe = RegExp(r'(\d{1,2})月(\d{1,2})日');
  static final RegExp _departRe =
      RegExp(r'([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})\s*开');
  static final RegExp _arriveRe =
      RegExp(r'([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})\s*到');
  static final RegExp _routeArrowRe = RegExp(
    r'([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})?\s*(?:开|出发)?\s*[—\-到至→,，]\s*([\u4e00-\u9fa5]{2,10}?)站?\s*(\d{1,2}:\d{2})?\s*(?:到|抵达)?',
  );
  static final RegExp _seatRe = RegExp(
    r'(\d{1,2}车\s*\d{1,3}[A-F甲乙丙丁上中下]?号?(?:[一二商务硬软卧座]+)?)',
  );
  static final RegExp _gateRe = RegExp(r'检票口[:：\s]*([A-Za-z0-9\-]+)');

  static bool looksLike12306Sms(String text) {
    if (text.trim().isEmpty) return false;
    if (!_trainNoRe.hasMatch(text)) return false;
    const hints = ['12306', '订单', '检票口', '您已购', '车', '开', '发车'];
    final score = hints.where(text.contains).length;
    return score >= 2;
  }

  static OfflineTrip? parse(String rawText, {DateTime? now}) {
    final text = rawText.trim();
    final trainMatch = _trainNoRe.firstMatch(text);
    if (trainMatch == null) return null;
    final trainNo = trainMatch.group(1)!.toUpperCase();

    final ref = now ?? DateTime.now();
    int year = ref.year;
    int month = ref.month;
    int day = ref.day;

    final fullDate = _fullDateRe.firstMatch(text);
    if (fullDate != null) {
      year = int.parse(fullDate.group(1)!);
      month = int.parse(fullDate.group(2)!);
      day = int.parse(fullDate.group(3)!);
    } else {
      final md = _monthDayRe.firstMatch(text);
      if (md != null) {
        month = int.parse(md.group(1)!);
        day = int.parse(md.group(2)!);
        final candidate = DateTime(year, month, day);
        final floorDate = DateTime(ref.year, ref.month, ref.day)
            .subtract(const Duration(days: 2));
        if (candidate.isBefore(floorDate)) {
          year += 1;
        }
      }
    }

    String departStation = '';
    String arriveStation = '';
    String? departHm;
    String? arriveHm;

    final afterTrain = text.substring(trainMatch.end);
    final depM = _departRe.firstMatch(afterTrain) ?? _departRe.firstMatch(text);
    if (depM != null) {
      departStation = _cleanStation(depM.group(1)!);
      departHm = depM.group(2);
    }

    final arrSearchStart = depM != null
        ? (text.indexOf(depM.group(0)!) + depM.group(0)!.length)
        : trainMatch.end;
    final arrM = _arriveRe.firstMatch(text.substring(arrSearchStart)) ??
        _arriveRe.firstMatch(text);
    if (arrM != null) {
      arriveStation = _cleanStation(arrM.group(1)!);
      arriveHm = arrM.group(2);
    }

    if (departStation.isEmpty || arriveStation.isEmpty) {
      final routeM = _routeArrowRe.firstMatch(afterTrain) ??
          _routeArrowRe.firstMatch(text);
      if (routeM != null) {
        if (departStation.isEmpty) {
          departStation = _cleanStation(routeM.group(1)!);
        }
        departHm ??= routeM.group(2);
        if (arriveStation.isEmpty) {
          arriveStation = _cleanStation(routeM.group(3)!);
        }
        arriveHm ??= routeM.group(4);
      }
    }

    if (departStation.isEmpty || arriveStation.isEmpty) return null;

    final depParts = (departHm ?? '09:00').split(':');
    final departTime = DateTime(
      year,
      month,
      day,
      int.parse(depParts[0]),
      int.parse(depParts[1]),
    );

    DateTime? arriveTime;
    if (arriveHm != null && arriveHm.contains(':')) {
      final arrParts = arriveHm.split(':');
      var arr = DateTime(
        year,
        month,
        day,
        int.parse(arrParts[0]),
        int.parse(arrParts[1]),
      );
      if (arr.isBefore(departTime)) {
        arr = arr.add(const Duration(days: 1));
      }
      arriveTime = arr;
    }

    final seat = _seatRe.firstMatch(text)?.group(1)?.trim() ?? '';
    final gate = _gateRe.firstMatch(text)?.group(1)?.trim() ?? '';

    return OfflineTrip(
      id: 'trip_${trainNo}_${departTime.millisecondsSinceEpoch}',
      trainNo: trainNo,
      departStation: departStation,
      arriveStation: arriveStation,
      departTime: departTime,
      arriveTime: arriveTime,
      seatInfo: seat,
      ticketGate: gate,
    );
  }

  static String _cleanStation(String raw) {
    var cleaned = raw.trim().replaceFirst(
          RegExp(r'^(?:次|从|由|在|开往|到|至|号|，|,|。)+'),
          '',
        );
    if (cleaned.endsWith('站')) {
      cleaned = cleaned.substring(0, cleaned.length - 1);
    }
    return cleaned;
  }
}
